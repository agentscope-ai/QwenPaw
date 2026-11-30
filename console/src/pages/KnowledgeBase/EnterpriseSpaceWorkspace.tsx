import {
  Alert,
  Breadcrumb,
  Button,
  Empty,
  Dropdown,
  Input,
  Modal,
  Pagination,
  Skeleton,
  Space,
  Table,
  Tag,
} from "antd";
import {
  ArrowLeft,
  FileText,
  FolderClosed,
  FolderPlus,
  MoreHorizontal,
  LockKeyhole,
  Plus,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  enterpriseKnowledgeApi,
  knowledgeSpacesApi,
  type EnterpriseDocument,
  type KnowledgeMoveTarget,
  type KnowledgeSpace,
} from "../../api/modules/knowledge";
import EnterpriseDocumentDetail, {
  documentSourceLabel,
} from "./EnterpriseDocumentDetail";
import KnowledgeAccessDialog from "./KnowledgeAccessDialog";
import KnowledgeIndexStatus from "./KnowledgeIndexStatus";
import KnowledgeMoveDialog, {
  knowledgeFolderTrail,
} from "./KnowledgeMoveDialog";
import KnowledgeRequestDialog from "./KnowledgeRequestDialog";
import KnowledgeSpaceEditor from "./KnowledgeSpaceEditor";
import {
  formatKnowledgeDate,
  isKnowledgeUnavailable,
  useKnowledgeData,
  useKnowledgeScroll,
} from "./knowledgeNavigation";
import KnowledgeBatchUpload from "../../features/files-workspace/KnowledgeBatchUpload";
import KnowledgeSourceTag from "../../features/files-workspace/KnowledgeSourceTag";
import { downloadFileFromUrl } from "../../utils/downloadFileFromUrl";
import styles from "./index.module.less";

const PAGE_SIZE = 20;
const ROOT = "root";
type ChangeLocation = (
  changes: Record<string, string | null>,
  replace?: boolean,
) => void;
interface WorkspaceProps {
  space: KnowledgeSpace;
  spaces: KnowledgeSpace[];
  folderId: string | null;
  documentId: string | null;
  document?: EnterpriseDocument;
  documentError?: unknown;
  versionId: string | null;
  query: string;
  revision: number;
  refresh: () => void;
  update: ChangeLocation;
  canOpenEnterprise: boolean;
}

type Dialog =
  | "space"
  | "spaceMembers"
  | "accessRequests"
  | "newFolder"
  | "editFolder"
  | "folderMembers"
  | { move: KnowledgeMoveTarget; name: string };

export default function EnterpriseSpaceWorkspace({
  space,
  spaces,
  folderId,
  documentId,
  document,
  documentError,
  versionId,
  query,
  revision,
  refresh,
  update,
  canOpenEnterprise,
}: WorkspaceProps) {
  const { t, i18n } = useTranslation();
  const [page, setPage] = useState(1);
  const [searchInput, setSearchInput] = useState(query);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [busy, setBusy] = useState(false);
  const [mutationFailed, setMutationFailed] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [withdrawTarget, setWithdrawTarget] =
    useState<EnterpriseDocument | null>(null);
  const uploadTarget = useRef<{ folderId: string | null; name: string }>({
    folderId,
    name: space.name,
  });
  const versionUploader = useRef<HTMLInputElement>(null);
  const versionTarget = useRef<string | null>(null);
  const close = () => setDialog(null);

  const loadFolders = useCallback(
    (signal: AbortSignal) => knowledgeSpacesApi.folders(space.id, signal),
    [space.id],
  );
  const directory = useKnowledgeData(space.id, revision, loadFolders);
  const folders = directory?.data?.items;
  const currentFolder = folderId
    ? folders?.find((folder) => folder.id === folderId)
    : null;
  const missingFolder = !!folderId && !!folders && !currentFolder;
  const parent = currentFolder?.parent_id
    ? folders?.find((folder) => folder.id === currentFolder.parent_id) ?? null
    : null;
  const trail = useMemo(
    () => knowledgeFolderTrail(folders ?? [], folderId),
    [folders, folderId],
  );
  const inFolder = !folderId || currentFolder !== undefined;
  const canManage = currentFolder?.can_manage ?? space.can_manage;
  const canUpload = currentFolder?.can_upload ?? space.can_upload;
  const loadDocuments = useCallback(
    (signal: AbortSignal) =>
      enterpriseKnowledgeApi.listInFolder(
        space.id,
        folderId,
        query,
        (page - 1) * PAGE_SIZE,
        PAGE_SIZE,
        signal,
      ),
    [space.id, folderId, query, page],
  );
  const listing = useKnowledgeData(
    inFolder ? JSON.stringify([space.id, folderId, query, page]) : null,
    revision,
    loadDocuments,
  );
  const position = useKnowledgeScroll<HTMLDivElement>(
    `enterprise:${space.id}:${folderId ?? ROOT}`,
    !!listing?.data,
  );

  useEffect(() => {
    setPage(1);
    setSearchInput(query);
  }, [query, folderId]);
  useEffect(() => {
    if (!listing?.data) return;
    const last = Math.max(1, Math.ceil(listing.data.total / PAGE_SIZE));
    if (page > last) setPage(last);
  }, [listing?.data, page]);

  const locateFolder = (id: string | null) =>
    update({ folderId: id, documentId: null, versionId: null, q: null });
  const locateDocument = (id: string, version: string | null = null) =>
    update({ documentId: id, versionId: version });
  const mutate = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setMutationFailed(false);
    try {
      await action();
      refresh();
      return true;
    } catch {
      setMutationFailed(true);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const displayDocument =
    document?.space_id === space.id && (document.folder_id ?? null) === folderId
      ? document
      : undefined;
  const targetFolderName = currentFolder?.name ?? space.name;
  return (
    <section className={styles.flatSpaceLayout} aria-label={space.name}>
      <header className={styles.spaceTopbar}>
        <Space align="start">
          <Button
            type="text"
            icon={<ArrowLeft size={18} />}
            aria-label={t("knowledge.space.back")}
            onClick={() =>
              update({
                spaceId: null,
                folderId: null,
                documentId: null,
                versionId: null,
                q: null,
              })
            }
          />
          <div>
            <h2>{space.name}</h2>
            <p className={styles.muted}>
              {space.description || "集中管理团队知识，按权限共享与引用"}
            </p>
          </div>
        </Space>
        <Space wrap>
          <Tag>{t(`knowledge.space.${space.visibility}`)}</Tag>
          <Dropdown
            trigger={["click"]}
            placement="bottomRight"
            menu={{
              items: [
                { key: "refresh", label: t("files.personalLibrary.refresh") },
                ...(space.can_manage
                  ? [
                      { key: "space", label: t("knowledge.space.settings") },
                      {
                        key: "spaceMembers",
                        label: t("knowledge.space.members"),
                      },
                      ...(space.allow_access_request
                        ? [
                            {
                              key: "accessRequests",
                              label: t("knowledge.requests.review"),
                            },
                          ]
                        : []),
                    ]
                  : []),
              ],
              onClick: ({ key }) => {
                if (key === "refresh") refresh();
                else setDialog(key as Dialog);
              },
            }}
          >
            <Button
              className={styles.moreButton}
              aria-label={`${space.name} 的知识库操作`}
              icon={<MoreHorizontal size={18} />}
            />
          </Dropdown>
        </Space>
      </header>
      <div
        className={`${styles.spaceContent} ${styles.flatSpaceContent}`}
        ref={position}
      >
        <div className={styles.contentHeader}>
          <Breadcrumb
            items={[
              {
                key: ROOT,
                title: (
                  <button
                    className={styles.textLink}
                    onClick={() => locateFolder(null)}
                  >
                    {space.name}
                  </button>
                ),
              },
              ...trail.map((folder) => ({
                key: folder.id,
                title: (
                  <button
                    className={styles.textLink}
                    onClick={() => locateFolder(folder.id)}
                  >
                    {folder.name}
                  </button>
                ),
              })),
            ]}
          />
          <Space wrap>
            <Button onClick={refresh}>
              {t("files.personalLibrary.refresh")}
            </Button>
            {inFolder && canManage && (
              <Button
                icon={<FolderPlus size={16} />}
                onClick={() => setDialog("newFolder")}
              >
                {t("knowledge.space.newFolder")}
              </Button>
            )}
            {inFolder && canUpload && (
              <Button
                type="primary"
                icon={<Plus size={16} />}
                onClick={() => {
                  uploadTarget.current = { folderId, name: targetFolderName };
                  setUploadOpen(true);
                }}
              >
                {t("knowledge.submitDocument")}
              </Button>
            )}
          </Space>
        </div>
        {!missingFolder && (
          <div className={styles.contentHeader}>
            <Input.Search
              className={styles.search}
              placeholder={t("knowledge.columns.searchDocuments")}
              aria-label={t("knowledge.columns.searchDocuments")}
              value={searchInput}
              maxLength={256}
              allowClear
              onChange={(event) => setSearchInput(event.target.value)}
              onSearch={(value) => update({ q: value.trim() || null }, true)}
            />
            {currentFolder && canManage && (
              <Dropdown
                trigger={["click"]}
                menu={{
                  items: [
                    {
                      key: "editFolder",
                      label: t("knowledge.space.editFolder"),
                    },
                    {
                      key: "folderMembers",
                      label: t("knowledge.space.folderMembers"),
                    },
                    { key: "move", label: t("knowledge.move.confirm") },
                  ],
                  onClick: ({ key }) =>
                    key === "move"
                      ? setDialog({
                          move: {
                            kind: "folder",
                            id: currentFolder.id,
                            space_id: space.id,
                            folder_id: currentFolder.parent_id,
                          },
                          name: currentFolder.name,
                        })
                      : setDialog(key as Dialog),
                }}
              >
                <Button icon={<MoreHorizontal size={16} />}>文件夹操作</Button>
              </Dropdown>
            )}
          </div>
        )}
        {mutationFailed && !uploadOpen && (
          <Alert
            className={styles.notice}
            showIcon
            type="error"
            message={t("knowledge.actionFailed")}
          />
        )}
        {missingFolder && (
          <Alert
            showIcon
            type="info"
            message={t("knowledge.locationUnavailable")}
            action={
              <Button size="small" onClick={() => locateFolder(null)}>
                {t("knowledge.space.root")}
              </Button>
            }
          />
        )}
        {!displayDocument &&
          !missingFolder &&
          !query &&
          !!folders?.some((folder) => folder.parent_id === folderId) && (
            <div className={styles.folderRows} aria-label="当前知识库文件夹">
              {folders
                .filter((folder) => folder.parent_id === folderId)
                .map((folder) => (
                  <div className={styles.folderRow} key={folder.id}>
                    <button
                      className={styles.folderRowLink}
                      onClick={() => locateFolder(folder.id)}
                    >
                      {folder.restricted ? (
                        <LockKeyhole size={20} />
                      ) : (
                        <FolderClosed size={20} />
                      )}
                      <span>{folder.name}</span>
                      {folder.restricted && (
                        <Tag>{t("knowledge.space.restrictedFolder")}</Tag>
                      )}
                    </button>
                    {folder.can_manage && (
                      <Dropdown
                        trigger={["click"]}
                        placement="bottomRight"
                        menu={{
                          items: [
                            {
                              key: "editFolder",
                              label: t("knowledge.space.editFolder"),
                            },
                            {
                              key: "folderMembers",
                              label: t("knowledge.space.folderMembers"),
                            },
                            { key: "move", label: t("knowledge.move.confirm") },
                          ],
                          onClick: ({ key }) => {
                            if (key === "move")
                              setDialog({
                                move: {
                                  kind: "folder",
                                  id: folder.id,
                                  space_id: space.id,
                                  folder_id: folder.parent_id,
                                },
                                name: folder.name,
                              });
                            else {
                              locateFolder(folder.id);
                              setDialog(key as Dialog);
                            }
                          },
                        }}
                      >
                        <Button
                          type="text"
                          className={styles.moreButton}
                          aria-label={`${folder.name} 的文件夹操作`}
                          icon={<MoreHorizontal size={18} />}
                        />
                      </Dropdown>
                    )}
                  </div>
                ))}
            </div>
          )}
        <div
          className={displayDocument ? styles.withPreview : styles.catalogList}
        >
          <div className={styles.catalogList}>
            {listing?.error ? (
              <Alert
                showIcon
                type="error"
                message={t("knowledge.loadFailed")}
              />
            ) : !listing?.data ? (
              !missingFolder && <Skeleton active paragraph={{ rows: 4 }} />
            ) : (
              <>
                <Table<EnterpriseDocument>
                  size="small"
                  dataSource={listing.data.items}
                  rowKey="id"
                  pagination={false}
                  tableLayout="fixed"
                  scroll={{ x: 1160 }}
                  locale={{
                    emptyText: (
                      <Empty
                        description={t(
                          query
                            ? "knowledge.noSearchResults"
                            : canUpload
                            ? "knowledge.space.emptyFolderUpload"
                            : "knowledge.noEnterpriseDocuments",
                        )}
                      />
                    ),
                  }}
                  columns={[
                    {
                      title: t("knowledge.columns.name"),
                      key: "name",
                      width: 252,
                      render: (_, row) => (
                        <button
                          className={`${styles.textLink} ${styles.documentLink}`}
                          title={row.name}
                          onClick={() => locateDocument(row.id)}
                        >
                          <FileText size={16} aria-hidden />
                          <span className={styles.fileName}>{row.name}</span>
                        </button>
                      ),
                    },
                    {
                      title: t("knowledge.columns.source"),
                      key: "source",
                      width: 106,
                      render: (_, row) => (
                        <KnowledgeSourceTag
                          sourceKind={row.source_kind}
                          sourceType={row.source_type}
                        >
                          {t(documentSourceLabel(row))}
                        </KnowledgeSourceTag>
                      ),
                    },
                    {
                      title: t("knowledge.columns.access"),
                      key: "visibility",
                      width: 120,
                      render: (_, row) => (
                        <Tag>
                          {t(
                            row.status !== "published"
                              ? "knowledge.space.reviewers"
                              : trail.some((node) => node.restricted)
                              ? "knowledge.space.restrictedFolder"
                              : `knowledge.space.${space.visibility}`,
                          )}
                        </Tag>
                      ),
                    },
                    {
                      title: t("knowledge.columns.updatedBy"),
                      key: "updatedBy",
                      width: 102,
                      render: (_, row) => row.updated_by_display_name || "—",
                    },
                    {
                      title: t("knowledge.columns.updated"),
                      key: "updated",
                      width: 155,
                      render: (_, row) =>
                        formatKnowledgeDate(row.updated_at, i18n.language),
                    },
                    {
                      title: t("knowledge.detail.publication"),
                      key: "status",
                      width: 94,
                      render: (_, row) => (
                        <Tag>{t(`knowledge.status.${row.status}`)}</Tag>
                      ),
                    },
                    {
                      title: t("knowledge.detail.index"),
                      key: "index",
                      width: 104,
                      render: (_, row) => (
                        <KnowledgeIndexStatus status={row.index_status} />
                      ),
                    },
                    {
                      title: t("knowledge.columns.actions"),
                      key: "actions",
                      width: 74,
                      fixed: "right",
                      render: (_, row) => (
                        <Dropdown
                          trigger={["click"]}
                          placement="bottomRight"
                          menu={{
                            items: [
                              {
                                key: "open",
                                label: t("knowledge.detail.preview"),
                              },
                              ...(row.can_download
                                ? [
                                    {
                                      key: "download",
                                      label: t(
                                        "files.personalLibrary.download",
                                      ),
                                    },
                                  ]
                                : []),
                              ...(row.can_edit
                                ? [
                                    {
                                      key: "uploadVersion",
                                      label: t("knowledge.uploadVersion"),
                                    },
                                  ]
                                : []),
                              ...((row.can_edit || row.can_publish) &&
                              row.pending_version_id
                                ? [
                                    {
                                      key: "pending",
                                      label: t(
                                        "knowledge.previewPendingVersion",
                                      ),
                                    },
                                  ]
                                : []),
                              ...(row.can_publish &&
                              (row.status !== "published" ||
                                row.pending_version_id)
                                ? [
                                    {
                                      key: "publish",
                                      label: t(
                                        row.pending_version_id
                                          ? "knowledge.publishVersion"
                                          : "knowledge.publish",
                                      ),
                                    },
                                  ]
                                : []),
                              ...(canManage
                                ? [
                                    {
                                      key: "move",
                                      label: t("knowledge.move.confirm"),
                                    },
                                  ]
                                : []),
                              ...(row.can_publish && row.status === "published"
                                ? [
                                    { type: "divider" as const },
                                    {
                                      key: "withdraw",
                                      label: t("knowledge.withdraw"),
                                      danger: true,
                                    },
                                  ]
                                : []),
                            ],
                            onClick: ({ key }) => {
                              if (key === "open") locateDocument(row.id);
                              if (key === "download")
                                void mutate(() =>
                                  downloadFileFromUrl(
                                    enterpriseKnowledgeApi.downloadUrl(
                                      row.id,
                                      row.current_version_id,
                                    ),
                                    row.name,
                                  ),
                                );
                              if (key === "uploadVersion") {
                                versionTarget.current = row.id;
                                versionUploader.current?.click();
                              }
                              if (key === "pending")
                                locateDocument(row.id, row.pending_version_id);
                              if (key === "publish")
                                void mutate(() =>
                                  enterpriseKnowledgeApi.publish(
                                    row.id,
                                    row.pending_version_id ??
                                      row.current_version_id,
                                  ),
                                );
                              if (key === "withdraw") setWithdrawTarget(row);
                              if (key === "move")
                                setDialog({
                                  move: {
                                    kind: "document",
                                    id: row.id,
                                    space_id: space.id,
                                    folder_id: currentFolder?.id ?? null,
                                  },
                                  name: row.name,
                                });
                            },
                          }}
                        >
                          <Button
                            type="text"
                            className={styles.moreButton}
                            disabled={busy}
                            aria-label={`${row.name} 的操作菜单`}
                            icon={<MoreHorizontal size={18} />}
                          />
                        </Dropdown>
                      ),
                    },
                  ]}
                />
                {listing.data.total > PAGE_SIZE && (
                  <Pagination
                    className={styles.pagination}
                    current={page}
                    total={listing.data.total}
                    pageSize={PAGE_SIZE}
                    showSizeChanger={false}
                    onChange={setPage}
                  />
                )}
              </>
            )}
          </div>
          {displayDocument && (
            <EnterpriseDocumentDetail
              key={displayDocument.id}
              document={displayDocument}
              revision={revision}
              versionId={versionId}
              onRefresh={refresh}
              scopeName={targetFolderName}
              onVersion={(id) => update({ versionId: id })}
              onClose={() =>
                update({ documentId: null, versionId: null }, true)
              }
            />
          )}
        </div>
        {documentId && Boolean(documentError) && (
          <Alert
            className={styles.notice}
            showIcon
            closable
            onClose={() => update({ documentId: null, versionId: null }, true)}
            type={isKnowledgeUnavailable(documentError) ? "info" : "error"}
            message={t(
              isKnowledgeUnavailable(documentError)
                ? "knowledge.locationUnavailable"
                : "knowledge.loadFailed",
            )}
          />
        )}
      </div>
      {uploadOpen && canUpload && (
        <KnowledgeBatchUpload
          open
          title={t("knowledge.submitDocument")}
          description={t("knowledge.space.uploadHint", {
            name: uploadTarget.current.name,
          })}
          upload={async (file) => {
            await enterpriseKnowledgeApi.uploadTo(
              space.id,
              uploadTarget.current.folderId,
              file,
            );
          }}
          onUploaded={refresh}
          onClose={() => setUploadOpen(false)}
        />
      )}
      {withdrawTarget && (
        <Modal
          open
          title={t("knowledge.space.withdrawConfirm")}
          okText={t("knowledge.withdraw")}
          cancelText={t("common.cancel")}
          okButtonProps={{ danger: true }}
          confirmLoading={busy}
          onCancel={() => !busy && setWithdrawTarget(null)}
          onOk={async () => {
            if (
              await mutate(() =>
                enterpriseKnowledgeApi.withdraw(withdrawTarget.id),
              )
            )
              setWithdrawTarget(null);
          }}
        >
          <p>{withdrawTarget.name}</p>
        </Modal>
      )}
      <input
        type="file"
        hidden
        ref={versionUploader}
        aria-label={t("knowledge.uploadVersion")}
        onChange={(event) => {
          const file = event.target.files?.[0];
          const id = versionTarget.current;
          event.currentTarget.value = "";
          versionTarget.current = null;
          if (file && id && !busy)
            void mutate(() => enterpriseKnowledgeApi.uploadVersion(id, file));
        }}
      />

      {dialog === "space" && space.can_manage && (
        <KnowledgeSpaceEditor
          kind="space"
          existing={space}
          canOpenEnterprise={canOpenEnterprise}
          onClose={close}
          onSaved={() => {
            close();
            refresh();
          }}
        />
      )}
      {dialog === "newFolder" && canManage && (
        <KnowledgeSpaceEditor
          kind="folder"
          spaceId={space.id}
          parent={currentFolder ?? null}
          onClose={close}
          onSaved={(folder) => {
            close();
            refresh();
            locateFolder(folder.id);
          }}
        />
      )}
      {dialog === "editFolder" && currentFolder?.can_manage && (
        <KnowledgeSpaceEditor
          kind="folder"
          spaceId={space.id}
          parent={parent}
          existing={currentFolder}
          onClose={close}
          onSaved={() => {
            close();
            refresh();
          }}
        />
      )}
      {((dialog === "spaceMembers" && space.can_manage) ||
        (dialog === "folderMembers" && currentFolder?.can_manage)) && (
        <KnowledgeAccessDialog
          spaceId={space.id}
          folderId={dialog === "folderMembers" ? folderId : null}
          name={dialog === "folderMembers" ? targetFolderName : space.name}
          onClose={close}
          onChanged={refresh}
        />
      )}
      {dialog === "accessRequests" && space.can_manage && (
        <KnowledgeRequestDialog
          space={space}
          review
          onClose={close}
          onChanged={refresh}
        />
      )}
      {typeof dialog === "object" && dialog && (
        <KnowledgeMoveDialog
          source={dialog.move}
          name={dialog.name}
          spaces={spaces}
          onClose={close}
          onMoved={(target) => {
            close();
            refresh();
            update({
              spaceId: target.space_id,
              folderId: target.kind === "folder" ? target.id : target.folder_id,
              documentId: target.kind === "document" ? target.id : null,
              versionId: null,
              q: null,
            });
          }}
        />
      )}
    </section>
  );
}
