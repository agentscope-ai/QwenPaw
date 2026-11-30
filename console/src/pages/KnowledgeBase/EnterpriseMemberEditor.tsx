import { Alert, Form, Modal, Segmented, Select, Tooltip } from "antd";
import { ShieldCheck, UserRound, UsersRound } from "lucide-react";
import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSharingApi,
  knowledgeSpacesApi,
  type EnterpriseGroupGrant,
  type EnterpriseMember,
  type EnterpriseMemberAssignment,
  type EnterpriseRole,
} from "../../api/modules/knowledge";
import { ApiRequestError } from "../../api/request";
import KnowledgeUserPicker, {
  type KnowledgeUserChoice,
} from "./KnowledgeUserPicker";
import EnterpriseGroupPicker from "./EnterpriseGroupPicker";
import { useKnowledgeData, useKnowledgeRefresh } from "./knowledgeNavigation";
import styles from "./EnterpriseMembers.module.less";

export default function EnterpriseMemberEditor({
  member,
  members,
  groupGrants,
  canGroupGrant,
  initialTarget = "user",
  busy,
  error,
  memberName,
  onSave,
  onGrantGroup,
  onClose,
}: {
  member: EnterpriseMember | null;
  members: EnterpriseMember[];
  groupGrants: EnterpriseGroupGrant[];
  canGroupGrant: boolean;
  initialTarget?: "user" | "group";
  busy: boolean;
  error: string;
  memberName: (member: EnterpriseMember) => string;
  onSave: (
    userId: string,
    role: EnterpriseRole,
    assignment: EnterpriseMemberAssignment,
  ) => void;
  onGrantGroup: (groupId: string) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [target, setTarget] = useState<"user" | "group">(
    canGroupGrant ? initialTarget : "user",
  );
  const [selected, setSelected] = useState<KnowledgeUserChoice | null>(null);
  const [selectedSnapshot, setSelectedSnapshot] =
    useState<EnterpriseMember | null>(null);
  const [groupId, setGroupId] = useState<string>();
  const [role, setRole] = useState<EnterpriseRole>(member?.role ?? "member");
  const [revision, refresh] = useKnowledgeRefresh();
  const groupResult = useKnowledgeData(
    target === "group" && canGroupGrant ? "enterprise-member-groups" : null,
    revision,
    knowledgeSpacesApi.groups,
  );
  const groups = groupResult?.data?.items ?? [];
  const groupLoading =
    target === "group" && (!groupResult || groupResult.revision !== revision);
  const groupError = groupResult?.error
    ? groupResult.error instanceof ApiRequestError
      ? groupResult.error.message
      : t("enterpriseManagement.groupsFailed", "用户组加载失败，请重试。")
    : groupResult?.data && !groupResult.data.can_manage
    ? t("enterpriseManagement.groupsDenied", "你没有管理企业用户组的权限。")
    : "";
  const alreadyGranted =
    groupId !== undefined &&
    groupGrants.some((item) => item.group_id === groupId);
  const groupMissing =
    groupId !== undefined &&
    !!groupResult?.data &&
    !groups.some((item) => item.id === groupId);
  const groupChanged = alreadyGranted || groupMissing;
  const userId = member?.user_id ?? selected?.user_id;
  const initialMember = member ?? selectedSnapshot;
  const currentMember = members.find((item) => item.user_id === userId);
  const stale =
    Boolean(userId) &&
    (Boolean(initialMember) !== Boolean(currentMember) ||
      (initialMember &&
        currentMember &&
        (initialMember.enabled !== currentMember.enabled ||
          initialMember.role !== currentMember.role ||
          initialMember.updated_at !== currentMember.updated_at ||
          initialMember.state_version !== currentMember.state_version ||
          initialMember.direct_grant !== currentMember.direct_grant)));
  const versionMissing = !!member && !member.state_version;
  const inherited = member?.direct_grant === false;
  const restoreUnavailable =
    !!member && !member.enabled && member.can_restore === false;
  const noRoleChange = !!member?.enabled && inherited && role === "member";
  const validUser =
    !!userId &&
    !stale &&
    !versionMissing &&
    !restoreUnavailable &&
    !noRoleChange;
  const validGroup =
    canGroupGrant && !!groupId && !groupLoading && !groupError && !groupChanged;
  const searchCandidates = useCallback(
    async (query: string, signal: AbortSignal) => {
      const candidates = await knowledgeSharingApi.candidates(query, signal);
      return candidates.filter((candidate) => {
        const existing = members.find(
          (item) => item.user_id === candidate.user_id,
        );
        return (
          !existing || (existing.direct_grant === false && !existing.paused)
        );
      });
    },
    [members],
  );
  const title = member
    ? member.enabled
      ? t("enterpriseManagement.editMember", "编辑成员权限")
      : t("enterpriseManagement.restoreMember", "恢复成员")
    : t("enterpriseManagement.addMember", "新增成员");
  const roleLabel = (value: EnterpriseRole) =>
    value === "manager"
      ? t("enterpriseManagement.managerRole", "企业知识管理员")
      : t("enterpriseManagement.memberRole", "成员");
  const groupUnavailable = t(
    "enterpriseManagement.groupGrantUnavailable",
    "完成数据库升级后可按用户组授权，请联系管理员完成更新。",
  );
  return (
    <Modal
      open
      title={title}
      width={520}
      onCancel={() => !busy && onClose()}
      onOk={() => {
        if (busy) return;
        if (target === "group" && validGroup && groupId) onGrantGroup(groupId);
        else if (target === "user" && validUser && userId)
          onSave(userId, role, {
            mode: member ? (member.enabled ? "edit" : "restore") : "add",
            ...(initialMember?.state_version
              ? { expected_version: initialMember.state_version }
              : {}),
          });
      }}
      closable={!busy}
      maskClosable={!busy}
      cancelButtonProps={{ disabled: busy }}
      okButtonProps={{
        disabled: busy || (target === "group" ? !validGroup : !validUser),
      }}
      confirmLoading={busy}
      okText={
        target === "group"
          ? t("enterpriseManagement.confirmGrantGroup", "确认授权")
          : t("enterpriseManagement.confirmSave", "确认保存")
      }
      cancelText={t("enterpriseManagement.cancel", "取消")}
    >
      {!member && (
        <>
          <Segmented<"user" | "group">
            className={styles.targetSwitch}
            block
            value={target}
            disabled={busy}
            options={[
              {
                value: "user",
                label: t("enterpriseManagement.userTarget", "用户"),
                icon: <UserRound size={16} />,
              },
              {
                value: "group",
                label: (
                  <Tooltip
                    title={!canGroupGrant ? groupUnavailable : undefined}
                  >
                    {t("enterpriseManagement.groupTarget", "用户组")}
                  </Tooltip>
                ),
                icon: <UsersRound size={16} />,
                disabled: !canGroupGrant,
              },
            ]}
            onChange={(value) => {
              setTarget(value);
              setSelected(null);
              setSelectedSnapshot(null);
              setGroupId(undefined);
            }}
          />
          {!canGroupGrant && (
            <div className={styles.fieldHint}>{groupUnavailable}</div>
          )}
        </>
      )}
      <Form layout="vertical" className={styles.editor}>
        <Form.Item
          label={
            target === "group"
              ? t("enterpriseManagement.groupTarget", "用户组")
              : t("enterpriseManagement.member", "成员")
          }
          required
        >
          {member ? (
            <div className={styles.selectedMember}>
              <UserRound size={17} />
              {memberName(member)}
            </div>
          ) : target === "user" ? (
            <KnowledgeUserPicker
              selected={selected}
              disabled={busy}
              searchCandidates={searchCandidates}
              onSelect={(choice) => {
                setSelected(choice);
                setSelectedSnapshot(
                  members.find((item) => item.user_id === choice?.user_id) ??
                    null,
                );
              }}
            />
          ) : (
            <EnterpriseGroupPicker
              groups={groups.filter(
                (group) =>
                  !groupGrants.some((grant) => grant.group_id === group.id),
              )}
              value={groupMissing || alreadyGranted ? undefined : groupId}
              loading={groupLoading}
              error={groupError}
              disabled={busy || !canGroupGrant}
              onChange={setGroupId}
              onRetry={refresh}
            />
          )}
        </Form.Item>
        <Form.Item label={t("enterpriseManagement.role", "企业知识角色")}>
          <Select<EnterpriseRole>
            value={target === "group" ? "member" : role}
            disabled={
              busy ||
              target === "group" ||
              (!!member && !member.enabled && inherited)
            }
            aria-label={t("enterpriseManagement.role", "企业知识角色")}
            onChange={setRole}
            options={(["member", "manager"] as const).map((value) => ({
              value,
              label: (
                <span className={styles.roleLabel}>
                  {value === "manager" ? (
                    <ShieldCheck size={16} />
                  ) : (
                    <UserRound size={16} />
                  )}
                  {roleLabel(value)}
                </span>
              ),
            }))}
          />
        </Form.Item>
      </Form>
      {target === "group" && !canGroupGrant && (
        <Alert
          className={styles.feedback}
          type="warning"
          showIcon
          message={groupUnavailable}
        />
      )}
      {target === "group" && groupChanged && (
        <Alert
          className={styles.feedback}
          type="warning"
          showIcon
          message={t(
            "enterpriseManagement.groupStateChanged",
            "用户组或授权状态已变化，请重新选择。",
          )}
        />
      )}
      {target === "user" && (stale || versionMissing) && (
        <Alert
          className={styles.feedback}
          type="warning"
          showIcon
          message={t(
            "enterpriseManagement.memberStateChanged",
            "成员状态已变化，请关闭弹窗后重试。",
          )}
        />
      )}
      {target === "user" && !stale && restoreUnavailable && (
        <Alert
          className={styles.feedback}
          type="warning"
          showIcon
          message={t(
            "enterpriseManagement.restoreUnavailable",
            "当前成员无法恢复，请检查账号状态及授权来源。",
          )}
        />
      )}
      {member && !member.enabled && !stale && !restoreUnavailable && (
        <Alert
          className={styles.feedback}
          type="info"
          showIcon
          message={
            inherited
              ? t(
                  "enterpriseManagement.restoreInheritedHint",
                  "恢复后继续按当前用户组授权使用，后续随用户组成员关系变化。",
                )
              : t(
                  "enterpriseManagement.restorePermissionHint",
                  "恢复后将重新启用此成员原有的企业知识授权。",
                )
          }
        />
      )}
      {member?.enabled && inherited && (
        <Alert
          className={styles.feedback}
          type="info"
          showIcon
          message={t(
            "enterpriseManagement.inheritedRoleHint",
            "此成员通过用户组获得成员资格。授予企业知识管理员角色会新增个人授权，退出用户组后仍然有效。",
          )}
        />
      )}
      {!member &&
        target === "user" &&
        selectedSnapshot?.direct_grant === false && (
          <Alert
            className={styles.feedback}
            type="info"
            showIcon
            message={t(
              "enterpriseManagement.directGrantHint",
              "保存后将新增个人授权，退出用户组不会撤销这份个人授权。",
            )}
          />
        )}
      {member?.enabled && member.role !== role && (
        <Alert
          className={styles.feedback}
          type="warning"
          showIcon
          message={t(
            "enterpriseManagement.roleChange",
            "将企业知识角色从「{{from}}」调整为「{{to}}」，确认保存后生效。",
            { from: roleLabel(member.role), to: roleLabel(role) },
          )}
        />
      )}
      {error && <Alert type="error" showIcon message={error} />}
    </Modal>
  );
}
