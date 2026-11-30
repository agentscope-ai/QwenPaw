import {
  Alert,
  Button,
  Empty,
  Input,
  Modal,
  Pagination,
  Select,
  Skeleton,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from "antd";
import {
  Download,
  FileText,
  Info,
  LibraryBig,
  Pencil,
  RefreshCw,
  Share2,
  Trash2,
  Upload,
} from "lucide-react";
import prettyBytes from "pretty-bytes";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../api/authSession";
import {
  personalLibraryApi,
  type PersonalLibraryDocument,
  type PersonalLibraryFolderScope,
  type PersonalLibraryIndexStatus,
  type PersonalLibraryFileType,
  type PersonalLibrarySourceKind,
} from "../../api/modules/personalLibrary";
import { ApiRequestError } from "../../api/request";
import { useAgentStore } from "../../stores/agentStore";
import type { AgentRequestContext } from "../../api/modules/agentRequestContext";
import type { FileLocator } from "./fileLocator";
import {
  DownloadCancelledError,
  downloadFileFromUrl,
} from "../../utils/downloadFileFromUrl";
import styles from "./PersonalWorkspaceNavigator.module.less";
import PersonalKnowledgeDetails from "./PersonalKnowledgeDetails";
import KnowledgeBatchUpload from "./KnowledgeBatchUpload";
import KnowledgeSourceTag from "./KnowledgeSourceTag";

interface PersonalLibraryPanelProps {
  refreshToken?: number;
  requestContext?: AgentRequestContext;
  locatorAgentId?: string;
  onShare?: (document: PersonalLibraryDocument) => void;
  onOpen?: (locator: FileLocator) => void;
  onDocumentChanged?: (
    id: string,
    document: PersonalLibraryDocument | null,
  ) => void;
  folderScope?: PersonalLibraryFolderScope;
  onMoveToFolder?: (document: PersonalLibraryDocument) => void;
}

type ManagementAction = "rename" | "move" | "delete";
type SourceFilter = "all" | PersonalLibrarySourceKind;
const PAGE_SIZE = 20;
const INDEX_POLL_MS = 2_500;

function hasInternalStoragePath(document: PersonalLibraryDocument) {
  return (
    document.relative_path.startsWith(`${document.id}/`) ||
    /^(?:artifacts|user_workspaces|user_libraries|workspaces|\.work)\//.test(
      document.relative_path,
    )
  );
}

function displayUpdatedAt(value: string, locale: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "—"
    : new Intl.DateTimeFormat(locale, {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      }).format(date);
}

export default function PersonalLibraryPanel(props: PersonalLibraryPanelProps) {
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  // A scope change discards dialogs, rows, pagination and pending UI callbacks.
  return (
    <LibraryContents
      key={JSON.stringify([
        generation,
        props.requestContext?.agentId,
        props.requestContext?.governance,
        props.folderScope?.folderId,
        props.folderScope?.rootOnly,
      ])}
      {...props}
    />
  );
}

function LibraryContents({
  refreshToken = 0,
  requestContext,
  locatorAgentId = requestContext?.agentId ?? "",
  onOpen,
  onDocumentChanged,
  onShare,
  folderScope,
}: PersonalLibraryPanelProps) {
  const { t, i18n } = useTranslation();
  const agents = useAgentStore((state) => state.agents);
  const [documents, setDocuments] = useState<PersonalLibraryDocument[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [source, setSource] = useState<SourceFilter>("all");
  const [fileType, setFileType] = useState<PersonalLibraryFileType | "all">(
    "all",
  );
  const [uploadOpen, setUploadOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [revision, setRevision] = useState(0);
  const [indexStatuses, setIndexStatuses] = useState<
    PersonalLibraryIndexStatus[]
  >([]);
  const [indexFailed, setIndexFailed] = useState(false);
  const [rebuildProgress, setRebuildProgress] = useState<{
    done: number;
    total: number;
  } | null>(null);
  const hasPendingIndexes =
    rebuildProgress === null &&
    indexStatuses.some((status) => status.status === "pending");
  const pendingIndexes = useRef(hasPendingIndexes);
  pendingIndexes.current = hasPendingIndexes;
  const rebuildController = useRef<AbortController>();
  const [editing, setEditing] = useState<{
    action: ManagementAction;
    document: PersonalLibraryDocument;
  } | null>(null);
  const [destination, setDestination] = useState("");
  const [operationError, setOperationError] = useState("");
  const [details, setDetails] = useState<PersonalLibraryDocument | null>(null);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const downloadPending = useRef<string | null>(null);
  const active = useRef(true);
  const pending = useRef(false);
  const generation = getAccessSessionGeneration();
  const current = () =>
    active.current && generation === getAccessSessionGeneration();

  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
      rebuildController.current?.abort();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const scopeArgs: [PersonalLibraryFolderScope?, PersonalLibraryFileType?] =
      fileType === "all"
        ? folderScope
          ? [folderScope]
          : []
        : [folderScope, fileType];
    setLoading(true);
    setDocuments([]);
    setLoadFailed(false);
    void personalLibraryApi
      .listPage(
        query,
        (page - 1) * PAGE_SIZE,
        PAGE_SIZE,
        requestContext,
        controller.signal,
        source === "all" ? undefined : source,
        ...scopeArgs,
      )
      .then((result) => {
        if (controller.signal.aborted || !current()) return;
        const lastPage = Math.max(1, Math.ceil(result.total / PAGE_SIZE));
        if (page > lastPage) {
          setPage(lastPage);
          return;
        }
        setDocuments(result.items);
        setTotal(result.total);
      })
      .catch(() => {
        if (!controller.signal.aborted && current()) setLoadFailed(true);
      })
      .finally(() => {
        if (!controller.signal.aborted && current()) setLoading(false);
      });
    return () => controller.abort();
  }, [
    query,
    page,
    source,
    fileType,
    refreshToken,
    revision,
    requestContext?.agentId,
    requestContext?.governance,
    folderScope?.folderId,
    folderScope?.rootOnly,
  ]);

  const download = async (document: PersonalLibraryDocument) => {
    if (pending.current || downloadPending.current || !current()) return;
    downloadPending.current = document.id;
    setDownloadingId(document.id);
    try {
      await downloadFileFromUrl(
        personalLibraryApi.downloadUrl(document.id),
        document.name,
        {
          preferResponseFilename: true,
        },
      );
    } catch (error) {
      if (current() && !(error instanceof DownloadCancelledError)) {
        message.error(t("files.personalLibrary.downloadFailed"));
      }
    } finally {
      downloadPending.current = null;
      if (current()) setDownloadingId(null);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    setIndexStatuses([]);
    setIndexFailed(false);
    void personalLibraryApi
      .indexStatus(requestContext, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted && current()) setIndexStatuses(result);
      })
      .catch(() => {
        if (!controller.signal.aborted && current()) setIndexFailed(true);
      });
    return () => controller.abort();
  }, [
    refreshToken,
    revision,
    requestContext?.agentId,
    requestContext?.governance,
  ]);

  useEffect(() => {
    if (!hasPendingIndexes) return;
    let timer: number | undefined;
    let request: AbortController | null = null;
    const schedule = () => {
      if (pendingIndexes.current && document.visibilityState === "visible")
        timer = window.setTimeout(poll, INDEX_POLL_MS);
    };
    const poll = async () => {
      timer = undefined;
      if (
        !pendingIndexes.current ||
        document.visibilityState !== "visible" ||
        request ||
        !current()
      )
        return;
      const controller = new AbortController();
      request = controller;
      try {
        const statuses = await personalLibraryApi.indexStatus(
          requestContext,
          controller.signal,
        );
        if (controller.signal.aborted || !current()) return;
        pendingIndexes.current = statuses.some(
          (status) => status.status === "pending",
        );
        setIndexStatuses(statuses);
        setIndexFailed(false);
        if (statuses.some((status) => status.status === "pending")) schedule();
      } catch {
        if (!controller.signal.aborted && current()) setIndexFailed(true);
      } finally {
        if (request === controller) request = null;
      }
    };
    const pause = () => {
      window.clearTimeout(timer);
      timer = undefined;
      request?.abort();
      request = null;
    };
    const onVisibility = () => {
      pause();
      if (document.visibilityState === "visible") void poll();
    };
    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      pause();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [
    hasPendingIndexes,
    refreshToken,
    revision,
    requestContext?.agentId,
    requestContext?.governance,
  ]);

  const rebuild = async () => {
    if (pending.current || !current()) return;
    const controller = new AbortController();
    rebuildController.current = controller;
    pending.current = true;
    setBusy(true);
    setRebuildProgress({ done: 0, total });
    try {
      // Pagination and search only affect display; rebuild still covers the whole library.
      const files = await personalLibraryApi.list("", requestContext);
      if (!current() || controller.signal.aborted) return;
      setRebuildProgress({ done: 0, total: files.length });
      let result: PersonalLibraryIndexStatus[] = [];
      for (let offset = 0; offset < files.length; offset += 5) {
        result = await personalLibraryApi.rebuildIndex(
          files.slice(offset, offset + 5).map((file) => file.id),
          requestContext,
          controller.signal,
        );
        if (!current() || controller.signal.aborted) return;
        setIndexStatuses(result);
        setIndexFailed(false);
        setRebuildProgress({
          done: Math.min(offset + 5, files.length),
          total: files.length,
        });
      }
      if (result.some((item) => item.status === "pending"))
        message.success(t("files.personalLibrary.index.rebuildQueued"));
      else if (result.some((item) => item.status !== "ready"))
        message.warning(t("files.personalLibrary.index.rebuildIncomplete"));
      else message.success(t("files.personalLibrary.index.rebuilt"));
    } catch {
      if (current() && !controller.signal.aborted)
        message.error(t("files.personalLibrary.index.rebuildFailed"));
    } finally {
      pending.current = false;
      if (current()) {
        setBusy(false);
        setRebuildProgress(null);
      }
    }
  };

  const failureMessage = (error: unknown, fallback: string) => {
    const detail = error instanceof Error ? error.message : "";
    if (detail.includes("library_document_exists"))
      return t("files.personalLibrary.uploadConflict");
    if (detail.includes("library_document_changed"))
      return t("files.personalLibrary.changed");
    if (
      detail.includes("invalid_library") ||
      detail.includes("library_symlink_denied")
    )
      return t("files.personalLibrary.invalidPath");
    if (
      error instanceof ApiRequestError &&
      (error.status === 403 || error.status === 404)
    )
      return t("files.personalLibrary.unavailable");
    return t(fallback);
  };

  const openAction = (
    action: ManagementAction,
    document: PersonalLibraryDocument,
  ) => {
    setEditing({ action, document });
    setDestination(
      action === "rename"
        ? document.name
        : hasInternalStoragePath(document)
        ? ""
        : document.relative_path,
    );
    setOperationError("");
  };

  const submit = async () => {
    if (!editing || pending.current || !current()) return;
    const { action, document } = editing;
    const value = destination.trim();
    if (
      action !== "delete" &&
      (!value || (action === "rename" && /[/\\]/.test(value)))
    ) {
      setOperationError(t("files.personalLibrary.invalidPath"));
      return;
    }
    const parent = document.relative_path.slice(
      0,
      document.relative_path.lastIndexOf("/") + 1,
    );
    pending.current = true;
    setBusy(true);
    setOperationError("");
    try {
      const deletion =
        action === "delete"
          ? await personalLibraryApi.remove(document, requestContext)
          : undefined;
      const changed =
        action === "delete"
          ? null
          : await personalLibraryApi.move(
              document,
              action === "rename" ? parent + value : value,
              requestContext,
            );
      if (!current()) return;
      setEditing(null);
      onDocumentChanged?.(document.id, changed);
      setRevision((previous) => previous + 1);
      if (deletion?.cleanup_pending) {
        message.warning(t("files.personalLibrary.deleteCleanupPending"));
      } else {
        message.success(
          t(
            deletion
              ? "files.personalLibrary.deleteSucceeded"
              : "files.personalLibrary.operationSucceeded",
          ),
        );
      }
    } catch (error) {
      if (current())
        setOperationError(
          failureMessage(error, "files.personalLibrary.operationFailed"),
        );
    } finally {
      pending.current = false;
      if (current()) setBusy(false);
    }
  };

  return (
    <section
      className={styles.libraryPanel}
      aria-label={t("files.personalLibrary.title")}
    >
      <header className={styles.sectionHeading}>
        <div>
          <strong>{t("files.personalLibrary.title")}</strong>
          <span>{t("files.personalLibrary.description")}</span>
        </div>
        <div>
          <Button
            icon={<RefreshCw size={16} />}
            loading={rebuildProgress !== null}
            disabled={
              loading || busy || (!query && source === "all" && total === 0)
            }
            onClick={() => void rebuild()}
          >
            {rebuildProgress === null
              ? t("files.personalLibrary.index.rebuild")
              : t("files.personalLibrary.index.progress", rebuildProgress)}
          </Button>
          <Button
            type="primary"
            icon={<Upload size={16} />}
            loading={busy && !editing && rebuildProgress === null}
            disabled={busy}
            onClick={() => setUploadOpen(true)}
          >
            {t("files.personalLibrary.upload")}
          </Button>
        </div>
      </header>
      <div className={styles.libraryToolbar}>
        <Select<SourceFilter>
          aria-label={t("files.personalLibrary.sourceFilter")}
          value={source}
          options={(["all", "uploaded", "generated", "unknown"] as const).map(
            (kind) => ({
              value: kind,
              label: t(`files.personalLibrary.sources.${kind}`),
            }),
          )}
          onChange={(kind) => {
            setSource(kind);
            setPage(1);
          }}
        />
        <Select<PersonalLibraryFileType | "all">
          aria-label="筛选文件格式"
          value={fileType}
          options={[
            { value: "all", label: "全部格式" },
            { value: "pdf", label: "PDF" },
            { value: "word", label: "Word 文档" },
            { value: "presentation", label: "演示文稿" },
            { value: "spreadsheet", label: "表格" },
            { value: "text", label: "文本与 Markdown" },
            { value: "other", label: "其他文件" },
          ]}
          onChange={(value) => {
            setFileType(value);
            setPage(1);
          }}
        />
        <Input.Search
          allowClear
          maxLength={256}
          placeholder={t("files.personalLibrary.search")}
          aria-label={t("files.personalLibrary.search")}
          onSearch={(value) => {
            setQuery(value.trim());
            setPage(1);
          }}
        />
        <Button
          disabled={busy}
          onClick={() => setRevision((value) => value + 1)}
        >
          {t("files.personalLibrary.refresh")}
        </Button>
      </div>
      {indexFailed && (
        <Alert
          type="warning"
          showIcon
          message={t("files.personalLibrary.index.loadFailed")}
          action={
            <Button onClick={() => setRevision((value) => value + 1)}>
              {t("files.personalLibrary.retry")}
            </Button>
          }
        />
      )}
      {loading ? (
        <Skeleton active paragraph={{ rows: 4 }} />
      ) : loadFailed ? (
        <Alert
          type="error"
          showIcon
          message={t("files.personalLibrary.loadFailed")}
          action={
            <Button onClick={() => setRevision((value) => value + 1)}>
              {t("files.personalLibrary.retry")}
            </Button>
          }
        />
      ) : documents.length === 0 ? (
        <Empty
          image={<LibraryBig size={44} />}
          description={t(
            query || source !== "all" || fileType !== "all"
              ? "files.personalLibrary.noMatches"
              : "files.personalLibrary.empty",
          )}
        />
      ) : (
        <Table<PersonalLibraryDocument>
          dataSource={documents}
          rowKey="id"
          pagination={false}
          size="small"
          tableLayout="fixed"
          scroll={{ x: 1180 }}
          columns={[
            {
              title: t("knowledge.columns.name", "名称"),
              key: "name",
              width: 260,
              render: (_, document) => (
                <div className={styles.libraryFileCell}>
                  <FileText size={16} aria-hidden />
                  <div>
                    <button
                      type="button"
                      className={styles.libraryFileName}
                      title={document.name}
                      onClick={() =>
                        onOpen?.({
                          category: "library",
                          agentId: locatorAgentId,
                          stableId: document.id,
                          relativePath: document.relative_path,
                        })
                      }
                    >
                      <span className={styles.libraryFileLabel}>
                        {document.name}
                      </span>
                    </button>
                    <Typography.Text
                      type="secondary"
                      className={styles.libraryFileLabel}
                    >
                      {prettyBytes(document.size ?? 0)}
                    </Typography.Text>
                  </div>
                </div>
              ),
            },
            {
              title: t("knowledge.columns.source", "内容来源"),
              key: "source",
              width: 150,
              render: (_, document) => {
                const sourceAgent = agents.find(
                  (agent) => agent.id === document.source_agent_key,
                );
                return (
                  <Space direction="vertical" size={0}>
                    <KnowledgeSourceTag sourceKind={document.source_kind}>
                      {t(
                        `files.personalLibrary.sources.${
                          document.source_kind ?? "unknown"
                        }`,
                      )}
                    </KnowledgeSourceTag>
                    {sourceAgent && (
                      <Typography.Text type="secondary">
                        {sourceAgent.name}
                      </Typography.Text>
                    )}
                  </Space>
                );
              },
            },
            {
              title: t("knowledge.columns.updated", "更新时间"),
              key: "updated",
              width: 150,
              render: (_, document) =>
                displayUpdatedAt(
                  document.updated_at,
                  i18n.resolvedLanguage || "zh-CN",
                ),
            },
            {
              title: t("knowledge.columns.ownership", "归属"),
              key: "ownership",
              width: 105,
              render: () => (
                <Tag>{t("knowledge.visibility.personal", "本人所有")}</Tag>
              ),
            },
            {
              title: t("knowledge.columns.index", "索引状态"),
              key: "index",
              width: 125,
              render: (_, document) => {
                const index = indexStatuses.find(
                  (item) => item.document_id === document.id,
                );
                const state = indexFailed
                  ? "unavailable"
                  : index?.status ?? "pending";
                return (
                  <Tooltip
                    title={t(`files.personalLibrary.index.help.${state}`)}
                  >
                    <Tag
                      color={
                        state === "ready"
                          ? "green"
                          : state === "pending"
                          ? "default"
                          : "orange"
                      }
                    >
                      {t(`files.personalLibrary.index.status.${state}`)}
                    </Tag>
                  </Tooltip>
                );
              },
            },
            {
              title: t("knowledge.columns.actions", "操作"),
              key: "actions",
              width: onShare ? 196 : 160,
              fixed: "right",
              render: (_, document) => {
                const actions = [
                  {
                    key: "details",
                    label: t("knowledge.details", "详情"),
                    icon: <Info size={16} />,
                    onClick: () => setDetails(document),
                  },
                  ...(onShare
                    ? [
                        {
                          key: "share",
                          label: t("knowledge.share"),
                          icon: <Share2 size={16} />,
                          onClick: () => onShare(document),
                        },
                      ]
                    : []),
                  {
                    key: "download",
                    label: t("files.personalLibrary.download"),
                    icon: <Download size={16} />,
                    onClick: () => void download(document),
                  },
                  {
                    key: "rename",
                    label: t("files.personalLibrary.rename"),
                    icon: <Pencil size={16} />,
                    onClick: () => openAction("rename", document),
                  },
                  {
                    key: "delete",
                    label: t("files.personalLibrary.delete"),
                    icon: <Trash2 size={16} />,
                    onClick: () => openAction("delete", document),
                  },
                ];
                return (
                  <div className={styles.libraryActions}>
                    {actions.map((action) => (
                      <Tooltip key={action.key} title={action.label}>
                        <Button
                          type="text"
                          className={styles.libraryActionButton}
                          aria-label={`${action.label}：${document.name}`}
                          icon={action.icon}
                          danger={action.key === "delete"}
                          loading={
                            action.key === "download" &&
                            downloadingId === document.id
                          }
                          disabled={
                            busy ||
                            (downloadingId !== null &&
                              (action.key === "download" ||
                                downloadingId === document.id))
                          }
                          onClick={action.onClick}
                        />
                      </Tooltip>
                    ))}
                  </div>
                );
              },
            },
          ]}
        />
      )}
      {!loadFailed && total > 0 && (
        <Pagination
          className={styles.libraryPagination}
          current={page}
          total={total}
          pageSize={PAGE_SIZE}
          showSizeChanger={false}
          disabled={loading || busy}
          onChange={setPage}
          showTotal={(count) => t("files.personalLibrary.total", { count })}
        />
      )}
      {uploadOpen && (
        <KnowledgeBatchUpload
          open
          onClose={() => setUploadOpen(false)}
          description="上传的资料仅归你所有，可在有权使用的智能体中引用。支持批量选择和拖拽。"
          upload={async (file) => {
            await personalLibraryApi.upload(
              file,
              requestContext,
              folderScope?.folderId,
            );
          }}
          onUploaded={() => {
            if (current()) setRevision((value) => value + 1);
          }}
        />
      )}
      <PersonalKnowledgeDetails
        document={details}
        context={requestContext}
        onClose={() => setDetails(null)}
        onVersion={(version) => {
          setDetails(null);
          onOpen?.({
            category: "library",
            agentId: locatorAgentId,
            stableId: version.id,
            relativePath: version.name,
          });
        }}
      />
      <Modal
        open={editing !== null}
        title={editing ? t("files.personalLibrary." + editing.action) : ""}
        onCancel={() => !busy && setEditing(null)}
        onOk={() => void submit()}
        confirmLoading={busy}
        closable={!busy}
        maskClosable={!busy}
        cancelButtonProps={{ disabled: busy }}
        okButtonProps={{ danger: editing?.action === "delete" }}
        okText={t("common.confirm")}
        cancelText={t("common.cancel")}
      >
        {editing && (
          <p>
            {hasInternalStoragePath(editing.document)
              ? editing.document.name
              : editing.document.relative_path}
          </p>
        )}
        {editing?.action === "delete" ? (
          <Alert
            showIcon
            type="warning"
            message={t("files.personalLibrary.deleteConfirm")}
          />
        ) : (
          <>
            <p>
              {t(
                editing?.action === "rename"
                  ? "files.personalLibrary.renameHint"
                  : "files.personalLibrary.moveHint",
              )}
            </p>
            <Input
              aria-label={t("files.personalLibrary.destinationPath")}
              value={destination}
              maxLength={1024}
              disabled={busy}
              onChange={(event) => setDestination(event.target.value)}
              onPressEnter={() => void submit()}
            />
          </>
        )}
        {operationError && (
          <Alert
            style={{ marginTop: 12 }}
            type="error"
            showIcon
            message={operationError}
          />
        )}
      </Modal>
    </section>
  );
}
