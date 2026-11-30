import {
  Alert,
  App,
  Button,
  Empty,
  Input,
  Modal,
  Skeleton,
  Table,
  Tooltip,
} from "antd";
import {
  Info,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Users,
} from "lucide-react";
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../../api/authSession";
import {
  knowledgeSpacesApi,
  type KnowledgeGroup,
} from "../../../api/modules/knowledge";
import {
  formatKnowledgeDate,
  useKnowledgeData,
  useKnowledgeRefresh,
} from "../../KnowledgeBase/knowledgeNavigation";
import UserGroupEditor from "./UserGroupEditor";
import UserGroupDetail from "./UserGroupDetail";
import { useUserGroupMutation } from "./userGroupOperations";
import styles from "./UserGroupsPanel.module.less";

export default function UserGroupsPanel() {
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  return <GroupManagement key={generation} />;
}

function GroupManagement() {
  const { t, i18n } = useTranslation();
  const { message } = App.useApp();
  const [revision, refresh] = useKnowledgeRefresh();
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [editor, setEditor] = useState<{ group: KnowledgeGroup | null } | null>(
    null,
  );
  const [deleting, setDeleting] = useState<KnowledgeGroup | null>(null);
  const load = useCallback(
    (signal: AbortSignal) => knowledgeSpacesApi.groups(signal),
    [],
  );
  const result = useKnowledgeData("groups", revision, load);
  const { busy, error, run, clearError } = useUserGroupMutation();
  const updating = result?.revision !== revision;
  const deleteUnavailable = t(
    "userGroups.deleteUnavailable",
    "完成数据库升级后可删除用户组，请联系管理员完成更新。",
  );
  useEffect(() => {
    if (result?.data?.can_manage === false) {
      setSelected(null);
      setEditor(null);
      setDeleting(null);
    }
  }, [result?.data?.can_manage]);

  if (!result)
    return (
      <div className={styles.panel}>
        <Skeleton active />
      </div>
    );
  if (result.error || !result.data)
    return (
      <div className={styles.panel}>
        <Alert
          type="error"
          showIcon
          message={t("userGroups.loadFailed", "用户组加载失败，请重试。")}
          action={
            <Button onClick={refresh} loading={updating}>
              {t("common.retry", "重试")}
            </Button>
          }
        />
      </div>
    );
  if (!result.data.can_manage)
    return (
      <div className={styles.panel}>
        <Alert
          type="info"
          showIcon
          message={t("userGroups.noPermission", "你没有用户组管理权限。")}
          description={t(
            "userGroups.permissionHint",
            "用户组由企业知识管理员维护。平台管理员身份不会自动获得企业知识管理权限，请联系企业知识管理员授权。",
          )}
        />
      </div>
    );
  const { items, can_delete: canDelete } = result.data;
  const term = query.trim().toLocaleLowerCase();
  const rows = items.filter(
    (group) =>
      !term ||
      [group.name, group.created_by_display_name].some(
        (value) => value?.toLocaleLowerCase().includes(term),
      ),
  );
  const beginDelete = (group: KnowledgeGroup) => {
    clearError();
    setDeleting(group);
  };
  const remove = () => {
    if (!deleting || !canDelete) return;
    const id = deleting.id;
    void run(
      () => knowledgeSpacesApi.deleteGroup(id),
      () => {
        setDeleting(null);
        if (selected === id) setSelected(null);
        refresh();
        message.success(t("userGroups.deleted", "用户组已删除。"));
      },
    );
  };

  return (
    <section
      className={styles.panel}
      aria-label={t("userGroups.title", "用户组管理")}
    >
      <header className={styles.heading}>
        <div>
          <h2>{t("userGroups.title", "用户组管理")}</h2>
          <p className={styles.subtitle}>
            {t(
              "userGroups.subtitle",
              "按团队维护成员，统一用于企业知识库和知识库创建资格的授权。",
            )}
          </p>
        </div>
        <Button
          type="primary"
          icon={<Plus size={16} />}
          onClick={() => setEditor({ group: null })}
          disabled={busy}
        >
          {t("userGroups.create", "创建用户组")}
        </Button>
      </header>
      <div className={styles.toolbar}>
        <Input
          className={styles.search}
          prefix={<Search size={16} />}
          allowClear
          maxLength={128}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          aria-label={t("userGroups.search", "搜索用户组或创建人")}
          placeholder={t("userGroups.search", "搜索用户组或创建人")}
        />
        <Button
          icon={<RefreshCw size={16} />}
          onClick={refresh}
          loading={updating}
          disabled={busy}
        >
          {t("common.refresh", "刷新")}
        </Button>
      </div>
      <Table<KnowledgeGroup>
        rowKey="id"
        size="small"
        dataSource={rows}
        loading={updating}
        pagination={{
          pageSize: 10,
          showSizeChanger: false,
          hideOnSinglePage: true,
        }}
        scroll={{ x: 760 }}
        locale={{
          emptyText: (
            <Empty
              description={
                term
                  ? t("userGroups.noMatches", "没有匹配的用户组")
                  : t(
                      "userGroups.empty",
                      "暂无用户组，创建一个团队分组开始管理成员。",
                    )
              }
            />
          ),
        }}
        columns={[
          {
            title: t("userGroups.name", "用户组名称"),
            key: "name",
            width: 240,
            render: (_, group) => (
              <button
                type="button"
                className={styles.groupName}
                onClick={() => setSelected(group.id)}
                aria-label={`${t("userGroups.view", "查看用户组")}：${
                  group.name
                }`}
              >
                <Users size={17} aria-hidden />
                <span>{group.name}</span>
              </button>
            ),
          },
          {
            title: t("userGroups.memberCount", "成员数"),
            key: "members",
            width: 85,
            render: (_, group) => group.member_count ?? "—",
          },
          {
            title: t("userGroups.createdBy", "创建人"),
            key: "createdBy",
            width: 140,
            render: (_, group) =>
              group.created_by_display_name ||
              t("userGroups.notRecorded", "未记录"),
          },
          {
            title: t("userGroups.updatedAt", "更新时间"),
            key: "updatedAt",
            width: 175,
            render: (_, group) =>
              formatKnowledgeDate(group.updated_at, i18n.language),
          },
          {
            title: t("knowledge.columns.actions", "操作"),
            key: "actions",
            width: 140,
            fixed: "right",
            render: (_, group) => (
              <div className={styles.actions}>
                <Tooltip title={t("userGroups.details", "查看详情与成员")}>
                  <Button
                    className={styles.actionButton}
                    type="text"
                    icon={<Info size={16} />}
                    aria-label={`${t(
                      "userGroups.details",
                      "查看详情与成员",
                    )}：${group.name}`}
                    onClick={() => setSelected(group.id)}
                    disabled={busy}
                  />
                </Tooltip>
                <Tooltip title={t("userGroups.rename", "重命名用户组")}>
                  <Button
                    className={styles.actionButton}
                    type="text"
                    icon={<Pencil size={16} />}
                    aria-label={`${t("userGroups.rename", "重命名用户组")}：${
                      group.name
                    }`}
                    onClick={() => setEditor({ group })}
                    disabled={busy}
                  />
                </Tooltip>
                <Tooltip
                  title={
                    canDelete
                      ? t("userGroups.delete", "删除用户组")
                      : deleteUnavailable
                  }
                >
                  <span>
                    <Button
                      className={styles.actionButton}
                      type="text"
                      danger
                      icon={<Trash2 size={16} />}
                      aria-label={`${t("userGroups.delete", "删除用户组")}：${
                        group.name
                      }`}
                      onClick={() => beginDelete(group)}
                      disabled={busy || !canDelete}
                    />
                  </span>
                </Tooltip>
              </div>
            ),
          },
        ]}
      />
      {!canDelete && <p className={styles.subtitle}>{deleteUnavailable}</p>}
      {selected && (
        <UserGroupDetail
          key={selected}
          groupId={selected}
          revision={revision}
          onClose={() => setSelected(null)}
          onChanged={refresh}
        />
      )}
      {editor && (
        <UserGroupEditor
          key={editor.group?.id ?? "new"}
          group={editor.group}
          onClose={() => setEditor(null)}
          onSaved={(group) => {
            if (!editor.group) setSelected(group.id);
            setEditor(null);
            refresh();
            message.success(t("userGroups.saved", "用户组已保存。"));
          }}
        />
      )}
      <Modal
        open={deleting !== null}
        title={t("userGroups.delete", "删除用户组")}
        onCancel={() => !busy && setDeleting(null)}
        onOk={remove}
        confirmLoading={busy}
        closable={!busy}
        maskClosable={!busy}
        cancelButtonProps={{ disabled: busy }}
        okButtonProps={{ danger: true }}
        okText={t("userGroups.confirmDelete", "确认删除")}
        cancelText={t("common.cancel", "取消")}
      >
        <p>
          {t("userGroups.deleteName", "即将删除用户组：")}
          <strong>{deleting?.name}</strong>
        </p>
        <Alert
          type="warning"
          showIcon
          message={t(
            "userGroups.deleteHint",
            "删除后，该组的成员关系、关联知识授权和知识库创建资格将被移除；用户账号和知识文件不会被删除。用户仍可保留通过其他途径获得的权限。",
          )}
        />
        {error && (
          <Alert
            className={styles.feedback}
            type="error"
            showIcon
            message={error}
          />
        )}
      </Modal>
    </section>
  );
}
