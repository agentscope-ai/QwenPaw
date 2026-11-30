import {
  Alert,
  App,
  Button,
  Descriptions,
  Drawer,
  Empty,
  Input,
  Modal,
  Skeleton,
  Table,
  Tooltip,
} from "antd";
import { Plus, RefreshCw, Search, UserMinus } from "lucide-react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type KnowledgeGroupMember,
} from "../../../api/modules/knowledge";
import KnowledgeUserPicker, {
  type KnowledgeUserChoice,
} from "../../KnowledgeBase/KnowledgeUserPicker";
import {
  formatKnowledgeDate,
  useKnowledgeData,
} from "../../KnowledgeBase/knowledgeNavigation";
import { useUserGroupMutation } from "./userGroupOperations";
import styles from "./UserGroupsPanel.module.less";

export default function UserGroupDetail({
  groupId,
  revision,
  onClose,
  onChanged,
}: {
  groupId: string;
  revision: number;
  onClose: () => void;
  onChanged: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { message } = App.useApp();
  const [query, setQuery] = useState("");
  const [user, setUser] = useState<KnowledgeUserChoice | null>(null);
  const [removing, setRemoving] = useState<KnowledgeGroupMember | null>(null);
  const { busy, error, run, clearError } = useUserGroupMutation();
  const load = useCallback(
    async (signal: AbortSignal) => {
      const [group, members] = await Promise.all([
        knowledgeSpacesApi.group(groupId, signal),
        knowledgeSpacesApi.groupMembers(groupId, signal),
      ]);
      return { group, members: members.items };
    },
    [groupId],
  );
  const result = useKnowledgeData(groupId, revision, load);
  const updating = result?.revision !== revision;
  const data = result?.data;
  const term = query.trim().toLocaleLowerCase();
  const members =
    data?.members.filter(
      (member) =>
        !term || member.display_name?.toLocaleLowerCase().includes(term),
    ) ?? [];
  const alreadyMember =
    !!user && !!data?.members.some((member) => member.user_id === user.user_id);
  const memberName = (member: KnowledgeGroupMember) =>
    member.display_name || t("userGroups.unnamedMember", "未命名成员");
  const searchCandidates = useCallback(
    (query: string, signal: AbortSignal) =>
      knowledgeSpacesApi.groupCandidates(groupId, query, signal),
    [groupId],
  );
  const add = () => {
    if (!user || !data || alreadyMember || updating) return;
    void run(
      () => knowledgeSpacesApi.setGroupMember(groupId, user.user_id, true),
      () => {
        setUser(null);
        onChanged();
        message.success(t("userGroups.memberAdded", "成员已加入用户组。"));
      },
    );
  };
  const remove = () => {
    if (!removing || !data) return;
    void run(
      () => knowledgeSpacesApi.setGroupMember(groupId, removing.user_id, false),
      () => {
        setRemoving(null);
        onChanged();
        message.success(t("userGroups.memberRemoved", "成员已移出用户组。"));
      },
    );
  };
  return (
    <Drawer
      open
      className={styles.drawer}
      title={data?.group.name ?? t("userGroups.details", "查看详情与成员")}
      width={620}
      onClose={() => !busy && onClose()}
      closable={!busy}
      maskClosable={!busy}
    >
      {!result ? (
        <Skeleton active />
      ) : result.error || !data ? (
        <Alert
          type="error"
          showIcon
          message={t(
            "userGroups.detailFailed",
            "用户组详情加载失败，可能已被删除或你已没有管理权限。请刷新重试。",
          )}
          action={
            <Button onClick={onChanged} loading={updating}>
              {t("common.retry", "重试")}
            </Button>
          }
        />
      ) : (
        <>
          <div className={styles.metadata}>
            <Descriptions
              column={1}
              size="small"
              items={[
                {
                  key: "name",
                  label: t("userGroups.name", "用户组名称"),
                  children: data.group.name,
                },
                {
                  key: "creator",
                  label: t("userGroups.createdBy", "创建人"),
                  children:
                    data.group.created_by_display_name ||
                    t("userGroups.notRecorded", "未记录"),
                },
                {
                  key: "created",
                  label: t("userGroups.createdAt", "创建时间"),
                  children: formatKnowledgeDate(
                    data.group.created_at,
                    i18n.language,
                  ),
                },
                {
                  key: "updated",
                  label: t("userGroups.updatedAt", "更新时间"),
                  children: formatKnowledgeDate(
                    data.group.updated_at,
                    i18n.language,
                  ),
                },
                {
                  key: "count",
                  label: t("userGroups.memberCount", "成员数"),
                  children: data.members.length,
                },
              ]}
            />
          </div>
          <section
            className={styles.memberSection}
            aria-label={t("userGroups.members", "用户组成员")}
          >
            <header className={styles.memberHeading}>
              <h3>{t("userGroups.members", "用户组成员")}</h3>
              <Button
                icon={<RefreshCw size={16} />}
                onClick={onChanged}
                loading={updating}
                disabled={busy}
              >
                {t("common.refresh", "刷新")}
              </Button>
            </header>
            <form
              className={styles.memberForm}
              onSubmit={(event) => {
                event.preventDefault();
                add();
              }}
            >
              <KnowledgeUserPicker
                selected={user}
                disabled={busy || updating}
                onSelect={setUser}
                searchCandidates={searchCandidates}
              />
              <Button
                htmlType="submit"
                type="primary"
                icon={<Plus size={16} />}
                disabled={!user || alreadyMember || updating}
                loading={busy && !removing}
              >
                {t("userGroups.addMember", "添加成员")}
              </Button>
              {alreadyMember && (
                <span>{t("userGroups.alreadyMember", "该用户已在组内。")}</span>
              )}
            </form>
            {error && !removing && (
              <Alert
                className={styles.feedback}
                type="error"
                showIcon
                message={error}
              />
            )}
            <Input
              className={styles.search}
              prefix={<Search size={16} />}
              allowClear
              value={query}
              maxLength={128}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t("userGroups.searchMembers", "搜索组内成员")}
              aria-label={t("userGroups.searchMembers", "搜索组内成员")}
            />
            <Table<KnowledgeGroupMember>
              rowKey="user_id"
              size="small"
              dataSource={members}
              loading={updating}
              pagination={{
                pageSize: 10,
                showSizeChanger: false,
                hideOnSinglePage: true,
              }}
              locale={{
                emptyText: (
                  <Empty
                    description={
                      term
                        ? t("userGroups.noMemberMatches", "没有匹配的成员")
                        : t("userGroups.noMembers", "该用户组还没有成员")
                    }
                  />
                ),
              }}
              columns={[
                {
                  title: t("userGroups.member", "成员"),
                  key: "name",
                  render: (_, member) => memberName(member),
                },
                {
                  title: t("knowledge.columns.actions", "操作"),
                  key: "actions",
                  width: 90,
                  render: (_, member) => (
                    <Tooltip title={t("userGroups.removeMember", "移出用户组")}>
                      <Button
                        type="text"
                        danger
                        className={styles.actionButton}
                        icon={<UserMinus size={17} />}
                        aria-label={`${t(
                          "userGroups.removeMember",
                          "移出用户组",
                        )}：${memberName(member)}`}
                        disabled={busy || updating}
                        onClick={() => {
                          clearError();
                          setRemoving(member);
                        }}
                      />
                    </Tooltip>
                  ),
                },
              ]}
            />
          </section>
        </>
      )}
      <Modal
        open={removing !== null}
        title={t("userGroups.removeMember", "移出用户组")}
        onCancel={() => !busy && setRemoving(null)}
        onOk={remove}
        confirmLoading={busy}
        closable={!busy}
        maskClosable={!busy}
        cancelButtonProps={{ disabled: busy }}
        okButtonProps={{ danger: true }}
        okText={t("userGroups.confirmRemove", "确认移出")}
        cancelText={t("common.cancel", "取消")}
      >
        <p>
          {t("userGroups.removeName", "即将移出成员：")}
          <strong>{removing && memberName(removing)}</strong>
        </p>
        <Alert
          type="warning"
          showIcon
          message={t(
            "userGroups.removeHint",
            "该成员将失去通过本用户组获得的知识权限和创建资格，已打开的相关访问可能中断。其他授权、账号与智能体权限不受影响。",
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
    </Drawer>
  );
}
