import {
  Alert,
  App,
  Button,
  Empty,
  Input,
  Modal,
  Select,
  Table,
  Tabs,
  Tag,
  Tooltip,
} from "antd";
import {
  Pencil,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  UserRound,
  UserRoundCheck,
  UserRoundMinus,
} from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import {
  getAccessSessionGeneration,
  subscribeAccessSessionGeneration,
} from "../../api/authSession";
import {
  enterpriseKnowledgeApi,
  type EnterpriseMember,
  type EnterpriseGroupGrant,
  type EnterpriseRole,
} from "../../api/modules/knowledge";
import { ApiRequestError } from "../../api/request";
import EnterpriseMemberEditor from "./EnterpriseMemberEditor";
import EnterpriseGroupGrantsPanel from "./EnterpriseGroupGrantsPanel";
import {
  formatKnowledgeDate,
  useKnowledgeData,
  useKnowledgeRefresh,
} from "./knowledgeNavigation";
import styles from "./EnterpriseMembers.module.less";

type PanelProps = {
  extraActions?: ReactNode;
  canDelete?: boolean;
  canGroupGrant?: boolean;
};

const canDeleteRecord = (member: EnterpriseMember) =>
  !member.enabled &&
  (member.can_delete ??
    (member.paused === true ||
      member.status === "no_source" ||
      member.status === undefined));

export default function EnterpriseMembersPanel(props: PanelProps) {
  const generation = useSyncExternalStore(
    subscribeAccessSessionGeneration,
    getAccessSessionGeneration,
  );
  return <EnterpriseMembersTable key={generation} {...props} />;
}

function EnterpriseMembersTable({
  extraActions,
  canDelete = false,
  canGroupGrant = false,
}: PanelProps) {
  const { t, i18n } = useTranslation();
  const { message } = App.useApp();
  const [revision, refresh] = useKnowledgeRefresh();
  const result = useKnowledgeData(
    "enterprise-members",
    revision,
    enterpriseKnowledgeApi.members,
  );
  const groupsResult = useKnowledgeData(
    canGroupGrant ? "enterprise-group-grants" : null,
    revision,
    enterpriseKnowledgeApi.groupGrants,
  );
  const [tab, setTab] = useState("members");
  const [query, setQuery] = useState("");
  const [roleFilter, setRoleFilter] = useState<EnterpriseRole | "all">("all");
  const [statusFilter, setStatusFilter] = useState<
    "all" | "active" | "inactive"
  >("all");
  const [editor, setEditor] = useState<{
    member: EnterpriseMember | null;
    target?: "user" | "group";
  } | null>(null);
  const [removing, setRemoving] = useState<EnterpriseMember | null>(null);
  const [deleting, setDeleting] = useState<EnterpriseMember | null>(null);
  const [revokingGroup, setRevokingGroup] =
    useState<EnterpriseGroupGrant | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const active = useRef(true);
  const generation = useRef(getAccessSessionGeneration()).current;
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  const errorText = (failure: unknown) =>
    failure instanceof ApiRequestError
      ? failure.message
      : t("enterpriseManagement.actionFailed", "操作未完成，请稍后重试。");
  const mutate = async (
    operation: () => Promise<unknown>,
    successMessage = t("enterpriseManagement.saved", "成员权限已更新"),
  ) => {
    const current = () =>
      active.current && generation === getAccessSessionGeneration();
    if (pending.current || !current()) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await operation();
      if (current()) {
        setEditor(null);
        setRemoving(null);
        setDeleting(null);
        setRevokingGroup(null);
        refresh();
        void message.success(successMessage);
      }
    } catch (failure) {
      if (current()) setError(errorText(failure));
    } finally {
      pending.current = false;
      if (current()) setBusy(false);
    }
  };
  const memberName = (member: EnterpriseMember) =>
    member.display_name?.trim() ||
    member.username?.trim() ||
    t("enterpriseManagement.unnamedMember", "未设置名称");
  const roleLabel = (role: EnterpriseRole) =>
    role === "manager"
      ? t("enterpriseManagement.managerRole", "企业知识管理员")
      : t("enterpriseManagement.memberRole", "成员");
  const roleContent = (role: EnterpriseRole) => (
    <span className={styles.roleLabel}>
      {role === "manager" ? <ShieldCheck size={15} /> : <UserRound size={15} />}
      {roleLabel(role)}
    </span>
  );
  const items = result?.data ?? [];
  const search = query.trim().toLocaleLowerCase();
  const filtered = items.filter(
    (member) =>
      (roleFilter === "all" || member.role === roleFilter) &&
      (statusFilter === "all" ||
        member.enabled === (statusFilter === "active")) &&
      (!search ||
        `${memberName(member)} ${member.username ?? ""}`
          .toLocaleLowerCase()
          .includes(search)),
  );
  const loading = !result || result.revision !== revision;
  const groupLoading =
    canGroupGrant && (!groupsResult || groupsResult.revision !== revision);
  const groupGrants = groupsResult?.data?.items ?? [];
  const groupAllowed = canGroupGrant && groupsResult?.data?.can_manage === true;
  const disabled = busy || loading;
  const deletionStale =
    deleting !== null &&
    !items.some(
      (member) =>
        member.user_id === deleting.user_id && canDeleteRecord(member),
    );
  const groupRevokeStale =
    revokingGroup !== null &&
    !groupGrants.some(
      (group) =>
        group.group_id === revokingGroup.group_id &&
        group.state_version === revokingGroup.state_version,
    );
  const deleteUnavailable = t(
    "enterpriseManagement.deleteUnavailable",
    "完成数据库升级后可删除成员记录，请联系管理员完成更新。",
  );
  const openEditor = (member: EnterpriseMember | null) => {
    setError("");
    setEditor({
      member,
      target: !member && tab === "groups" ? "group" : "user",
    });
  };
  if (result?.error) {
    return (
      <Alert
        type="error"
        showIcon
        message={errorText(result.error)}
        action={
          <Button onClick={refresh} loading={loading}>
            {t("enterpriseManagement.retry", "重新加载")}
          </Button>
        }
      />
    );
  }
  return (
    <section
      className={styles.panel}
      aria-label={t("enterpriseManagement.membersTitle", "企业知识成员")}
    >
      <div className={styles.header}>
        <h2>
          {t("enterpriseManagement.membersTitle", "企业知识成员")}
          <span className={styles.count}>{items.length}</span>
        </h2>
        <div className={styles.headerActions}>
          {extraActions}
          <Button
            type="primary"
            icon={<Plus size={16} />}
            disabled={disabled || groupLoading}
            onClick={() => openEditor(null)}
          >
            {t("enterpriseManagement.addMember", "新增成员")}
          </Button>
        </div>
      </div>
      <Tabs
        activeKey={tab}
        onChange={setTab}
        items={[
          {
            key: "members",
            label: t("enterpriseManagement.membersTab", "成员"),
            children: (
              <>
                <div className={styles.toolbar}>
                  <Input
                    className={styles.search}
                    allowClear
                    prefix={<Search size={16} />}
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder={t(
                      "enterpriseManagement.searchMembers",
                      "搜索成员姓名",
                    )}
                    aria-label={t(
                      "enterpriseManagement.searchMembers",
                      "搜索成员姓名",
                    )}
                  />
                  <Select
                    className={styles.filter}
                    value={roleFilter}
                    onChange={setRoleFilter}
                    aria-label={t(
                      "enterpriseManagement.filterRole",
                      "筛选企业知识角色",
                    )}
                    options={[
                      {
                        value: "all",
                        label: t("enterpriseManagement.allRoles", "全部角色"),
                      },
                      ...(["member", "manager"] as const).map((role) => ({
                        value: role,
                        label: roleContent(role),
                      })),
                    ]}
                  />
                  <Select
                    className={styles.filter}
                    value={statusFilter}
                    onChange={setStatusFilter}
                    aria-label={t(
                      "enterpriseManagement.filterStatus",
                      "筛选成员状态",
                    )}
                    options={[
                      {
                        value: "all",
                        label: t(
                          "enterpriseManagement.allStatuses",
                          "全部状态",
                        ),
                      },
                      {
                        value: "active",
                        label: t("enterpriseManagement.active", "已加入"),
                      },
                      {
                        value: "inactive",
                        label: t(
                          "enterpriseManagement.inactiveStatuses",
                          "未生效",
                        ),
                      },
                    ]}
                  />
                  <Tooltip
                    title={t("enterpriseManagement.refresh", "刷新成员")}
                  >
                    <Button
                      icon={<RefreshCw size={16} />}
                      aria-label={t("enterpriseManagement.refresh", "刷新成员")}
                      onClick={refresh}
                      loading={loading}
                      disabled={busy}
                    />
                  </Tooltip>
                </div>
                <Table<EnterpriseMember>
                  rowKey="user_id"
                  dataSource={filtered}
                  loading={loading}
                  scroll={{ x: 1100 }}
                  pagination={{
                    pageSize: 10,
                    showSizeChanger: false,
                    hideOnSinglePage: true,
                  }}
                  locale={{
                    emptyText: (
                      <Empty
                        image={Empty.PRESENTED_IMAGE_SIMPLE}
                        description={
                          items.length
                            ? t(
                                "enterpriseManagement.noMatches",
                                "没有匹配的成员",
                              )
                            : t(
                                "enterpriseManagement.noMembers",
                                "暂无企业知识成员",
                              )
                        }
                      />
                    ),
                  }}
                  columns={[
                    {
                      title: t("enterpriseManagement.name", "成员姓名"),
                      key: "name",
                      width: 240,
                      render: (_, member) => (
                        <div className={styles.identity}>
                          <strong>{memberName(member)}</strong>
                          {member.username &&
                            member.username !== memberName(member) && (
                              <small>{member.username}</small>
                            )}
                        </div>
                      ),
                    },
                    {
                      title: t("enterpriseManagement.role", "企业知识角色"),
                      dataIndex: "role",
                      width: 200,
                      render: (role: EnterpriseRole) => (
                        <Tag color={role === "manager" ? "blue" : "default"}>
                          {roleContent(role)}
                        </Tag>
                      ),
                    },
                    {
                      title: t("enterpriseManagement.source", "授权来源"),
                      key: "source",
                      width: 230,
                      render: (_, member) => (
                        <div className={styles.sourceTags}>
                          {member.direct_grant !== false && (
                            <Tag color="blue">
                              {t(
                                "enterpriseManagement.directSource",
                                "个人授权",
                              )}
                            </Tag>
                          )}
                          {member.source_groups?.map((group) => (
                            <Tag color="cyan" key={group.id}>
                              {group.name}
                            </Tag>
                          ))}
                          {member.direct_grant === false &&
                            !member.source_groups?.length && (
                              <Tag>
                                {t(
                                  "enterpriseManagement.noSource",
                                  "暂无授权来源",
                                )}
                              </Tag>
                            )}
                        </div>
                      ),
                    },
                    {
                      title: t("enterpriseManagement.status", "成员状态"),
                      key: "status",
                      width: 120,
                      render: (_, member) => (
                        <Tag color={member.enabled ? "success" : "default"}>
                          {member.status === "no_source"
                            ? t("enterpriseManagement.noSource", "暂无授权来源")
                            : member.status === "inactive_account"
                            ? t(
                                "enterpriseManagement.accountInactive",
                                "账号已停用",
                              )
                            : member.status === "paused"
                            ? t("enterpriseManagement.paused", "已暂停")
                            : member.enabled
                            ? t("enterpriseManagement.active", "已加入")
                            : t("enterpriseManagement.inactive", "已移除")}
                        </Tag>
                      ),
                    },
                    {
                      title: t("enterpriseManagement.updatedAt", "更新时间"),
                      dataIndex: "updated_at",
                      width: 190,
                      render: (value: string | undefined) =>
                        formatKnowledgeDate(value, i18n.language),
                    },
                    {
                      title: t("enterpriseManagement.actions", "操作"),
                      key: "actions",
                      width: 120,
                      render: (_, member) => (
                        <div className={styles.rowActions}>
                          <Tooltip
                            title={
                              member.enabled
                                ? t(
                                    "enterpriseManagement.editMember",
                                    "编辑成员权限",
                                  )
                                : member.can_restore === false
                                ? t(
                                    "enterpriseManagement.restoreUnavailable",
                                    "当前成员无法恢复，请检查账号状态及授权来源。",
                                  )
                                : t(
                                    "enterpriseManagement.restoreMember",
                                    "恢复成员",
                                  )
                            }
                          >
                            <Button
                              className={styles.actionButton}
                              icon={
                                member.enabled ? (
                                  <Pencil size={16} />
                                ) : (
                                  <UserRoundCheck size={16} />
                                )
                              }
                              disabled={
                                disabled ||
                                (!member.enabled &&
                                  member.can_restore === false)
                              }
                              onClick={() => openEditor(member)}
                              aria-label={
                                member.enabled
                                  ? t(
                                      "enterpriseManagement.editNamedMember",
                                      "编辑成员权限：{{name}}",
                                      { name: memberName(member) },
                                    )
                                  : t(
                                      "enterpriseManagement.restoreNamedMember",
                                      "恢复成员：{{name}}",
                                      { name: memberName(member) },
                                    )
                              }
                            />
                          </Tooltip>
                          {(member.enabled ||
                            (member.status === "inactive_account" &&
                              !member.paused)) && (
                            <Tooltip
                              title={t(
                                "enterpriseManagement.removeMember",
                                "移除成员",
                              )}
                            >
                              <Button
                                danger
                                className={styles.actionButton}
                                icon={<UserRoundMinus size={16} />}
                                disabled={disabled}
                                onClick={() => {
                                  setError("");
                                  setRemoving(member);
                                }}
                                aria-label={t(
                                  "enterpriseManagement.removeNamedMember",
                                  "移除成员：{{name}}",
                                  { name: memberName(member) },
                                )}
                              />
                            </Tooltip>
                          )}
                          {canDeleteRecord(member) && (
                            <Tooltip
                              title={
                                canDelete
                                  ? t(
                                      "enterpriseManagement.deleteMember",
                                      "删除成员记录",
                                    )
                                  : deleteUnavailable
                              }
                            >
                              <span>
                                <Button
                                  danger
                                  className={styles.actionButton}
                                  icon={<Trash2 size={16} />}
                                  disabled={disabled || !canDelete}
                                  onClick={() => {
                                    setError("");
                                    setDeleting(member);
                                  }}
                                  aria-label={t(
                                    "enterpriseManagement.deleteNamedMember",
                                    "删除成员记录：{{name}}",
                                    { name: memberName(member) },
                                  )}
                                />
                              </span>
                            </Tooltip>
                          )}
                        </div>
                      ),
                    },
                  ]}
                />
              </>
            ),
          },
          {
            key: "groups",
            label: t("enterpriseManagement.groupGrantsTab", "用户组授权"),
            children: canGroupGrant ? (
              <EnterpriseGroupGrantsPanel
                items={groupGrants}
                loading={groupLoading}
                error={
                  groupsResult?.error
                    ? errorText(groupsResult.error)
                    : groupsResult?.data && !groupsResult.data.can_manage
                    ? t(
                        "enterpriseManagement.groupsDenied",
                        "你没有管理企业用户组的权限。",
                      )
                    : ""
                }
                disabled={busy || !groupAllowed}
                revision={revision}
                onRefresh={refresh}
                onRevoke={(group) => {
                  setError("");
                  setRevokingGroup(group);
                }}
              />
            ) : (
              <Alert
                showIcon
                type="info"
                message={t(
                  "enterpriseManagement.groupGrantUnavailable",
                  "完成数据库升级后可按用户组授权，请联系管理员完成更新。",
                )}
              />
            ),
          },
        ]}
      />
      {editor && (
        <EnterpriseMemberEditor
          key={editor.member?.user_id ?? "new"}
          member={editor.member}
          members={items}
          groupGrants={groupGrants}
          canGroupGrant={groupAllowed}
          initialTarget={editor.target}
          busy={disabled || groupLoading}
          error={error}
          memberName={memberName}
          onClose={() => setEditor(null)}
          onSave={(id, role, assignment) => {
            if (!disabled)
              void mutate(() =>
                enterpriseKnowledgeApi.member(id, role, assignment),
              );
          }}
          onGrantGroup={(id) => {
            if (!disabled && groupAllowed && !groupLoading)
              void mutate(
                () => enterpriseKnowledgeApi.grantGroup(id),
                t("enterpriseManagement.groupGranted", "用户组授权已生效"),
              );
          }}
        />
      )}
      {removing && (
        <Modal
          open
          title={t("enterpriseManagement.removeMember", "移除成员")}
          okText={t("enterpriseManagement.confirmRemove", "确认移除")}
          cancelText={t("enterpriseManagement.cancel", "取消")}
          okButtonProps={{ danger: true, disabled }}
          confirmLoading={busy}
          closable={!busy}
          maskClosable={!busy}
          cancelButtonProps={{ disabled: busy }}
          onCancel={() => !busy && setRemoving(null)}
          onOk={() => {
            if (!disabled)
              void mutate(() =>
                enterpriseKnowledgeApi.removeMember(removing.user_id),
              );
          }}
        >
          <p>
            {t(
              "enterpriseManagement.removeConfirm",
              "确认将「{{name}}」移出企业知识成员？移除后将失去通过企业成员身份获得的知识权限。",
              { name: memberName(removing) },
            )}
          </p>
          {error && <Alert showIcon type="error" message={error} />}
        </Modal>
      )}
      {deleting && (
        <Modal
          open
          title={t("enterpriseManagement.deleteMember", "删除成员记录")}
          okText={t("enterpriseManagement.confirmDelete", "确认删除")}
          cancelText={t("enterpriseManagement.cancel", "取消")}
          okButtonProps={{
            danger: true,
            disabled: disabled || !canDelete || deletionStale,
          }}
          confirmLoading={busy}
          closable={!busy}
          maskClosable={!busy}
          cancelButtonProps={{ disabled: busy }}
          onCancel={() => !busy && setDeleting(null)}
          onOk={() => {
            if (!disabled && canDelete && !deletionStale)
              void mutate(
                () => enterpriseKnowledgeApi.deleteMember(deleting.user_id),
                t("enterpriseManagement.deleted", "企业成员记录已删除"),
              );
          }}
        >
          <p>
            {t(
              "enterpriseManagement.deleteConfirm",
              "确认删除「{{name}}」的企业成员记录及其企业知识授权？平台账号、知识文件和历史记录将保留，重新加入不会恢复原有授权。",
              { name: memberName(deleting) },
            )}
          </p>
          {!canDelete && (
            <Alert
              className={styles.feedback}
              showIcon
              type="warning"
              message={deleteUnavailable}
            />
          )}
          {deletionStale && (
            <Alert
              className={styles.feedback}
              showIcon
              type="warning"
              message={t(
                "enterpriseManagement.memberStateChanged",
                "成员状态已变化，请关闭弹窗后重试。",
              )}
            />
          )}
          {error && <Alert showIcon type="error" message={error} />}
        </Modal>
      )}
      {revokingGroup && (
        <Modal
          open
          title={t("enterpriseManagement.revokeGroup", "撤销用户组授权")}
          okText={t("enterpriseManagement.confirmRevokeGroup", "确认撤销")}
          cancelText={t("enterpriseManagement.cancel", "取消")}
          okButtonProps={{
            danger: true,
            disabled:
              disabled || groupLoading || !groupAllowed || groupRevokeStale,
          }}
          confirmLoading={busy}
          closable={!busy}
          maskClosable={!busy}
          cancelButtonProps={{ disabled: busy }}
          onCancel={() => !busy && setRevokingGroup(null)}
          onOk={() => {
            if (!disabled && !groupLoading && groupAllowed && !groupRevokeStale)
              void mutate(
                () =>
                  enterpriseKnowledgeApi.revokeGroup(
                    revokingGroup.group_id,
                    revokingGroup.state_version,
                  ),
                t("enterpriseManagement.groupRevoked", "用户组授权已撤销"),
              );
          }}
        >
          <p>
            {t(
              "enterpriseManagement.revokeGroupConfirm",
              "确认撤销「{{name}}」（当前 {{count}} 位成员）的企业成员授权？通过该组获得的资格将失效，个人授权和其他用户组授权仍保留。",
              { name: revokingGroup.name, count: revokingGroup.member_count },
            )}
          </p>
          {(groupRevokeStale || !groupAllowed) && (
            <Alert
              className={styles.feedback}
              showIcon
              type="warning"
              message={t(
                "enterpriseManagement.groupStateChanged",
                "用户组或授权状态已变化，请重新选择。",
              )}
            />
          )}
          {error && <Alert showIcon type="error" message={error} />}
        </Modal>
      )}
    </section>
  );
}
