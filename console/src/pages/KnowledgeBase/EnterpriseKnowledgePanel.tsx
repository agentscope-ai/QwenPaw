import {
  Alert,
  Button,
  Dropdown,
  Empty,
  Input,
  Segmented,
  Skeleton,
  Space,
  Table,
  Tag,
} from "antd";
import {
  FolderClosed,
  LayoutGrid,
  List,
  LockKeyhole,
  MoreHorizontal,
  Plus,
  Search,
  Settings2,
  UsersRound,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  enterpriseKnowledgeApi,
  knowledgeSpacesApi,
  type KnowledgeSpace,
} from "../../api/modules/knowledge";
import EnterpriseSpaceWorkspace from "./EnterpriseSpaceWorkspace";
import KnowledgeAccessDialog from "./KnowledgeAccessDialog";
import KnowledgeRequestDialog from "./KnowledgeRequestDialog";
import KnowledgeSpaceEditor from "./KnowledgeSpaceEditor";
import {
  formatKnowledgeDate,
  useKnowledgeData,
  useKnowledgeNavigation,
  useKnowledgeRefresh,
} from "./knowledgeNavigation";
import styles from "./index.module.less";
import { useAuthStore } from "../../stores/authStore";
export default function EnterpriseKnowledgePanel() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const isAdmin = useAuthStore(
    (state) => state.user?.platform_role === "admin",
  );
  const { params, update } = useKnowledgeNavigation();
  const spaceId = params.get("spaceId");
  const folderId = params.get("folderId");
  const documentId = params.get("documentId");
  const versionId = params.get("versionId");
  const query = params.get("q") ?? "";
  const [revision, refresh] = useKnowledgeRefresh();
  const [create, setCreate] = useState(false);
  const [editing, setEditing] = useState<KnowledgeSpace | null>(null);
  const [members, setMembers] = useState<KnowledgeSpace | null>(null);
  const [review, setReview] = useState<KnowledgeSpace | null>(null);
  const [homeQuery, setHomeQuery] = useState("");
  const [view, setView] = useState<"cards" | "list">("cards");
  const [request, setRequest] = useState<KnowledgeSpace | null>(null);
  const [requested, setRequested] = useState<string[]>([]);
  const inventory = useKnowledgeData(
    "spaces",
    revision,
    knowledgeSpacesApi.list,
  );
  const spaces = inventory?.data?.items;
  const selectedSpace = spaces?.find(
    (space) => space.id === spaceId && space.role !== null,
  );
  const loadDocument = useCallback(
    (signal: AbortSignal) =>
      enterpriseKnowledgeApi.document(documentId!, versionId, signal),
    [documentId, versionId],
  );
  const doc = useKnowledgeData(
    documentId ? JSON.stringify([documentId, versionId]) : null,
    revision,
    loadDocument,
  );

  useEffect(() => {
    if (!doc?.data?.space_id || !spaces || doc.revision !== revision) return;
    const actualSpace = doc.data.space_id;
    const actualFolder = doc.data.folder_id ?? null;
    if (
      !spaces.some((space) => space.id === actualSpace && space.role !== null)
    )
      return;
    if (actualSpace !== spaceId || actualFolder !== folderId) {
      update({ spaceId: actualSpace, folderId: actualFolder, q: null }, true);
    }
  }, [spaces, spaceId, folderId, doc, revision, update]);

  const waitingForLocation =
    !!(spaceId || documentId) &&
    !inventory?.error &&
    (!spaces || (!spaceId && !!documentId && !doc?.data && !doc?.error));
  if (waitingForLocation) {
    return (
      <section
        className={styles.catalog}
        aria-label="正在加载知识库详情"
        aria-busy="true"
      >
        <Skeleton active title paragraph={{ rows: 8 }} />
      </section>
    );
  }

  if (selectedSpace && spaces) {
    return (
      <EnterpriseSpaceWorkspace
        key={selectedSpace.id}
        space={selectedSpace}
        spaces={spaces}
        folderId={folderId}
        documentId={documentId}
        document={doc?.data}
        documentError={doc?.error}
        versionId={versionId}
        query={query}
        revision={revision}
        refresh={refresh}
        update={update}
        canOpenEnterprise={inventory.data?.can_open_enterprise === true}
      />
    );
  }

  const canCreate = inventory?.data?.can_create === true;
  const canGovern = inventory?.data?.can_manage_groups === true;
  const visibleSpaces = spaces?.filter((space) =>
    `${space.name} ${space.description ?? ""} ${space.owner_display_name ?? ""}`
      .toLocaleLowerCase()
      .includes(homeQuery.trim().toLocaleLowerCase()),
  );
  const openSpace = (item: KnowledgeSpace) =>
    update({
      spaceId: item.id,
      folderId: null,
      documentId: null,
      versionId: null,
      q: null,
    });
  const more = (item: KnowledgeSpace) => (
    <Dropdown
      trigger={["click"]}
      menu={{
        items: [
          {
            key: "open",
            label: t("knowledge.space.open", { defaultValue: "进入知识库" }),
            disabled: item.role === null,
          },
          ...(item.can_request
            ? [
                {
                  key: "request",
                  label: t(
                    requested.includes(item.id)
                      ? "knowledge.requests.submitted"
                      : "knowledge.requests.apply",
                  ),
                  disabled: requested.includes(item.id),
                },
              ]
            : []),
          ...(item.can_manage
            ? [
                { key: "settings", label: t("knowledge.space.settings") },
                { key: "members", label: t("knowledge.space.members") },
                ...(item.allow_access_request
                  ? [{ key: "review", label: t("knowledge.requests.review") }]
                  : []),
              ]
            : []),
        ],
        onClick: ({ key }) => {
          if (key === "open") openSpace(item);
          if (key === "request") setRequest(item);
          if (key === "settings") setEditing(item);
          if (key === "members") setMembers(item);
          if (key === "review") setReview(item);
        },
      }}
    >
      <Button
        type="text"
        className={styles.moreButton}
        aria-label={`${item.name} 的操作菜单`}
        icon={<MoreHorizontal size={19} />}
      />
    </Dropdown>
  );
  return (
    <section className={styles.catalog} aria-label={t("knowledge.enterprise")}>
      <header className={styles.row}>
        <div>
          <h2 className={styles.heading}>{t("knowledge.space.home")}</h2>
          <p className={styles.muted}>{t("knowledge.space.homeDescription")}</p>
        </div>
        <Space wrap>
          <Button onClick={refresh}>
            {t("files.personalLibrary.refresh")}
          </Button>
          {canGovern && (
            <Button
              icon={<UsersRound size={16} />}
              onClick={() =>
                navigate(isAdmin ? "/admin/users?tab=groups" : "/user-groups")
              }
            >
              {t("adminUsers.groupTab", "用户组")}
            </Button>
          )}
          {canGovern && (
            <Button
              icon={<Settings2 size={16} />}
              onClick={() => navigate("/enterprise-management")}
            >
              {t("nav.enterpriseManagement", "企业管理")}
            </Button>
          )}
          {canCreate && (
            <Button
              type="primary"
              icon={<Plus size={16} />}
              onClick={() => setCreate(true)}
            >
              {t("knowledge.space.newSpace")}
            </Button>
          )}
        </Space>
      </header>
      <div className={styles.catalogToolbar}>
        <Input
          allowClear
          prefix={<Search size={16} />}
          value={homeQuery}
          onChange={(event) => setHomeQuery(event.target.value)}
          aria-label="搜索企业知识库"
          placeholder="搜索知识库名称、说明或负责人"
        />
        <Segmented
          value={view}
          onChange={(value) => setView(value as "cards" | "list")}
          options={[
            { value: "cards", icon: <LayoutGrid size={16} />, label: "卡片" },
            { value: "list", icon: <List size={16} />, label: "列表" },
          ]}
        />
      </div>
      {(spaceId || documentId) &&
        spaces &&
        (!documentId || Boolean(doc?.error)) && (
          <Alert
            className={styles.notice}
            message={t("knowledge.locationUnavailable")}
            closable
            onClose={() =>
              update(
                {
                  spaceId: null,
                  folderId: null,
                  documentId: null,
                  versionId: null,
                },
                true,
              )
            }
            showIcon
            type="info"
          />
        )}
      {inventory?.error ? (
        <Alert showIcon type="error" message={t("knowledge.loadFailed")} />
      ) : !spaces ? (
        <Skeleton active paragraph={{ rows: 5 }} />
      ) : spaces.length === 0 ? (
        <Empty
          description={t(
            canCreate
              ? "knowledge.space.emptyCreate"
              : "knowledge.space.emptyUnavailable",
          )}
        />
      ) : visibleSpaces?.length === 0 ? (
        <Empty description="没有匹配的知识库，请调整搜索条件。" />
      ) : view === "cards" ? (
        <div className={styles.spaceCards}>
          {visibleSpaces?.map((item) => (
            <article key={item.id} className={styles.spaceCard}>
              <div className={styles.spaceCardTop}>
                <span className={styles.spaceFolderIcon}>
                  <FolderClosed size={29} aria-hidden />
                </span>
                {more(item)}
              </div>
              <button
                className={styles.spaceCardTitle}
                disabled={item.role === null}
                onClick={() => openSpace(item)}
              >
                {item.name}
                {item.visibility === "restricted" && (
                  <LockKeyhole size={14} aria-hidden />
                )}
              </button>
              <p className={styles.spaceCardDescription}>
                {item.description || "集中管理资料，供有权限的成员查看和引用。"}
              </p>
              <Space wrap size={4}>
                <Tag>{t(`knowledge.space.${item.visibility}`)}</Tag>
                {item.role && (
                  <Tag>{t(`knowledge.space.roles.${item.role}`)}</Tag>
                )}
                {item.role === null && <Tag>暂无访问权限</Tag>}
              </Space>
              <dl className={styles.spaceCardMeta}>
                <div>
                  <dt>{t("knowledge.columns.owner")}</dt>
                  <dd>{item.owner_display_name || "—"}</dd>
                </div>
                <div>
                  <dt>{t("knowledge.columns.documentCount")}</dt>
                  <dd>{item.document_count}</dd>
                </div>
              </dl>
              <div className={styles.spaceCardFoot}>
                <span>
                  {formatKnowledgeDate(item.updated_at, i18n.language)}
                </span>
                {item.role === null && item.can_request && (
                  <Button
                    size="small"
                    disabled={requested.includes(item.id)}
                    onClick={() => setRequest(item)}
                  >
                    {t(
                      requested.includes(item.id)
                        ? "knowledge.requests.submitted"
                        : "knowledge.requests.apply",
                    )}
                  </Button>
                )}
              </div>
            </article>
          ))}
        </div>
      ) : (
        <Table<KnowledgeSpace>
          size="middle"
          rowKey="id"
          pagination={false}
          dataSource={visibleSpaces}
          columns={[
            {
              title: t("knowledge.columns.name"),
              key: "name",
              render: (_, item) => (
                <div>
                  {item.role === null ? (
                    <Space wrap>
                      <strong>{item.name}</strong>
                      {item.can_request && (
                        <Button
                          size="small"
                          disabled={requested.includes(item.id)}
                          onClick={() => setRequest(item)}
                        >
                          {t(
                            requested.includes(item.id)
                              ? "knowledge.requests.submitted"
                              : "knowledge.requests.apply",
                          )}
                        </Button>
                      )}
                    </Space>
                  ) : (
                    <button
                      className={styles.textLink}
                      onClick={() =>
                        update({
                          spaceId: item.id,
                          folderId: null,
                          documentId: null,
                          versionId: null,
                          q: null,
                        })
                      }
                    >
                      {item.visibility === "restricted" ? (
                        <LockKeyhole size={15} />
                      ) : (
                        <FolderClosed size={17} />
                      )}
                      {item.name}
                    </button>
                  )}
                  {item.role && item.description && (
                    <p className={styles.muted}>{item.description}</p>
                  )}
                </div>
              ),
            },
            {
              title: t("knowledge.columns.owner"),
              key: "owner",
              render: (_, item) => item.owner_display_name || "—",
            },
            {
              title: t("knowledge.columns.visibility"),
              key: "visibility",
              render: (_, item) => (
                <Tag>{t(`knowledge.space.${item.visibility}`)}</Tag>
              ),
            },
            {
              title: t("knowledge.columns.myRole"),
              key: "role",
              render: (_, item) =>
                item.role ? t(`knowledge.space.roles.${item.role}`) : "—",
            },
            {
              title: t("knowledge.columns.documentCount"),
              dataIndex: "document_count",
              align: "right",
            },
            {
              title: t("knowledge.columns.updated"),
              key: "time",
              render: (_, item) =>
                formatKnowledgeDate(item.updated_at, i18n.language),
            },
            {
              title: t("knowledge.columns.actions"),
              key: "actions",
              width: 74,
              fixed: "right",
              render: (_, item) => more(item),
            },
          ]}
          scroll={{ x: 700 }}
        />
      )}
      {editing?.can_manage && (
        <KnowledgeSpaceEditor
          kind="space"
          existing={editing}
          canOpenEnterprise={inventory?.data?.can_open_enterprise === true}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            refresh();
          }}
        />
      )}
      {members?.can_manage && (
        <KnowledgeAccessDialog
          spaceId={members.id}
          folderId={null}
          name={members.name}
          onClose={() => setMembers(null)}
          onChanged={refresh}
        />
      )}
      {review?.can_manage && review.allow_access_request && (
        <KnowledgeRequestDialog
          space={review}
          review
          onClose={() => setReview(null)}
          onChanged={refresh}
        />
      )}
      {create && canCreate && (
        <KnowledgeSpaceEditor
          kind="space"
          canOpenEnterprise={inventory?.data?.can_open_enterprise === true}
          onClose={() => setCreate(false)}
          onSaved={(space) => {
            setCreate(false);
            refresh();
            update({
              spaceId: space.id,
              folderId: null,
              documentId: null,
              versionId: null,
              q: null,
            });
          }}
        />
      )}
      {request?.can_request && (
        <KnowledgeRequestDialog
          space={request}
          onClose={() => setRequest(null)}
          onChanged={() => {
            setRequested((ids) => [...ids, request.id]);
            refresh();
          }}
        />
      )}
    </section>
  );
}
