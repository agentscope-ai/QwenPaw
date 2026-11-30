import { Alert, Button, Drawer, Empty, Input, Table, Tag, Tooltip } from "antd";
import { Eye, RefreshCw, Search, ShieldMinus, UsersRound } from "lucide-react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type EnterpriseGroupGrant,
} from "../../api/modules/knowledge";
import { ApiRequestError } from "../../api/request";
import { useKnowledgeData, useKnowledgeRefresh } from "./knowledgeNavigation";
import styles from "./EnterpriseMembers.module.less";

export default function EnterpriseGroupGrantsPanel({
  items,
  loading,
  error,
  disabled,
  revision,
  onRefresh,
  onRevoke,
}: {
  items: EnterpriseGroupGrant[];
  loading: boolean;
  error: string;
  disabled: boolean;
  revision: number;
  onRefresh: () => void;
  onRevoke: (group: EnterpriseGroupGrant) => void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string>();
  const group = items.find((item) => item.group_id === selected);
  const [memberRevision, refreshMembers] = useKnowledgeRefresh();
  const loadMembers = useCallback(
    (signal: AbortSignal) =>
      knowledgeSpacesApi.groupMembers(group?.group_id ?? "", signal),
    [group?.group_id],
  );
  const members = useKnowledgeData(
    group ? `${group.group_id}:${group.state_version}` : null,
    revision + memberRevision,
    loadMembers,
  );
  const memberLoading =
    !!group && (!members || members.revision !== revision + memberRevision);
  return (
    <>
      <div className={styles.toolbar}>
        <Input
          className={styles.search}
          allowClear
          prefix={<Search size={16} />}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          aria-label={t(
            "enterpriseManagement.searchGrantedGroups",
            "搜索已授权用户组",
          )}
          placeholder={t(
            "enterpriseManagement.searchGrantedGroups",
            "搜索已授权用户组",
          )}
        />
        <Tooltip
          title={t("enterpriseManagement.refreshGroupGrants", "刷新用户组授权")}
        >
          <Button
            icon={<RefreshCw size={16} />}
            disabled={disabled}
            loading={loading}
            onClick={onRefresh}
            aria-label={t(
              "enterpriseManagement.refreshGroupGrants",
              "刷新用户组授权",
            )}
          />
        </Tooltip>
      </div>
      {error ? (
        <Alert
          type="error"
          showIcon
          message={error}
          action={
            <Button onClick={onRefresh}>
              {t("enterpriseManagement.retry", "重新加载")}
            </Button>
          }
        />
      ) : (
        <Table<EnterpriseGroupGrant>
          rowKey="group_id"
          dataSource={items.filter((item) =>
            item.name
              .toLocaleLowerCase()
              .includes(query.trim().toLocaleLowerCase()),
          )}
          loading={loading}
          pagination={{
            pageSize: 10,
            hideOnSinglePage: true,
            showSizeChanger: false,
          }}
          scroll={{ x: 650 }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={t(
                  "enterpriseManagement.noGroupGrants",
                  "暂无用户组授权",
                )}
              />
            ),
          }}
          columns={[
            {
              title: t("enterpriseManagement.groupName", "用户组名称"),
              key: "name",
              render: (_, item) => (
                <span className={styles.groupOption}>
                  <UsersRound size={17} />
                  {item.name}
                </span>
              ),
            },
            {
              title: t("enterpriseManagement.groupSize", "当前成员数"),
              dataIndex: "member_count",
              width: 140,
            },
            {
              title: t("enterpriseManagement.role", "企业知识角色"),
              key: "role",
              width: 180,
              render: () => (
                <Tag color="blue">
                  {t("enterpriseManagement.memberRole", "成员")}
                </Tag>
              ),
            },
            {
              title: t("enterpriseManagement.actions", "操作"),
              key: "actions",
              width: 130,
              render: (_, item) => (
                <div className={styles.rowActions}>
                  <Tooltip
                    title={t(
                      "enterpriseManagement.viewGroupMembers",
                      "查看组成员",
                    )}
                  >
                    <Button
                      className={styles.actionButton}
                      icon={<Eye size={16} />}
                      disabled={disabled || loading}
                      onClick={() => setSelected(item.group_id)}
                      aria-label={t(
                        "enterpriseManagement.viewNamedGroup",
                        "查看组成员：{{name}}",
                        { name: item.name },
                      )}
                    />
                  </Tooltip>
                  <Tooltip
                    title={t(
                      "enterpriseManagement.revokeGroup",
                      "撤销用户组授权",
                    )}
                  >
                    <Button
                      danger
                      className={styles.actionButton}
                      icon={<ShieldMinus size={16} />}
                      disabled={disabled || loading || !item.state_version}
                      onClick={() => onRevoke(item)}
                      aria-label={t(
                        "enterpriseManagement.revokeNamedGroup",
                        "撤销用户组授权：{{name}}",
                        { name: item.name },
                      )}
                    />
                  </Tooltip>
                </div>
              ),
            },
          ]}
        />
      )}
      <Drawer
        destroyOnHidden
        open={selected !== undefined}
        width={520}
        title={
          group?.name ??
          t("enterpriseManagement.viewGroupMembers", "查看组成员")
        }
        onClose={() => setSelected(undefined)}
      >
        {!group ? (
          <Alert
            showIcon
            type="info"
            message={t(
              "enterpriseManagement.groupStateChanged",
              "用户组或授权状态已变化，请重新选择。",
            )}
          />
        ) : (
          <>
            <div className={styles.header}>
              <h2>
                {t("enterpriseManagement.groupCurrentMembers", "当前组成员")}
              </h2>
              <Button
                icon={<RefreshCw size={16} />}
                loading={memberLoading}
                onClick={refreshMembers}
              >
                {t("enterpriseManagement.refresh", "刷新成员")}
              </Button>
            </div>
            {members?.error ? (
              <Alert
                showIcon
                type="error"
                message={
                  members.error instanceof ApiRequestError
                    ? members.error.message
                    : t(
                        "enterpriseManagement.groupMembersFailed",
                        "组成员加载失败，请重试。",
                      )
                }
              />
            ) : (
              <Table
                rowKey="user_id"
                loading={memberLoading}
                dataSource={members?.data?.items ?? []}
                pagination={{
                  pageSize: 10,
                  showSizeChanger: false,
                  hideOnSinglePage: true,
                }}
                locale={{
                  emptyText: t(
                    "enterpriseManagement.emptyGroup",
                    "该用户组暂无成员，后续加入成员后将自动获得资格。",
                  ),
                }}
                columns={[
                  {
                    key: "name",
                    title: t("enterpriseManagement.name", "成员姓名"),
                    render: (_, item) =>
                      item.display_name ||
                      t("enterpriseManagement.unnamedMember", "未设置名称"),
                  },
                ]}
              />
            )}
          </>
        )}
      </Drawer>
    </>
  );
}
