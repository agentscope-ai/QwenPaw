import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Button,
  Empty,
  Modal,
  Popconfirm,
  Select,
  Skeleton,
  Tag,
} from "antd";
import { useTranslation } from "react-i18next";
import { agentsApi } from "@/api/modules/agents";
import type { AgentMember, ShareableUser } from "@/api/types/agents";
import { useAppMessage } from "@/hooks/useAppMessage";
import PeopleMultiSelect, {
  PersonIdentity,
} from "@/components/Sharing/PeopleMultiSelect";
import { SharingSurface } from "@/components/Sharing/SharingSurface";
import {
  shareWithPeople,
  shareFailureText,
  type ShareFailure,
} from "@/components/Sharing/shareBatch";
import { userIdentityLabel } from "@/utils/userDisplay";
import styles from "@/components/Sharing/SharePeople.module.less";

interface AgentMembersModalProps {
  open: boolean;
  agentId: string | null;
  onClose: () => void;
  onChanged: () => void | Promise<void>;
}

export function AgentMembersModal({
  open,
  agentId,
  onClose,
  onChanged,
}: AgentMembersModalProps) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [members, setMembers] = useState<AgentMember[]>([]);
  const [users, setUsers] = useState<ShareableUser[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [role, setRole] = useState<AgentMember["role"]>("user");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [progress, setProgress] = useState("");
  const [failures, setFailures] = useState<
    Array<ShareFailure & { name: string }>
  >([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const generation = useRef(0);

  const load = useCallback(async () => {
    if (!open || !agentId) return;
    const current = generation.current;
    setLoading(true);
    setLoadFailed(false);
    try {
      const [memberList, directory] = await Promise.all([
        agentsApi.listMembers(agentId),
        agentsApi.listShareableUsers(),
      ]);
      if (current !== generation.current) return;
      setMembers(memberList);
      setUsers(directory);
    } catch {
      if (current === generation.current) setLoadFailed(true);
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, [agentId, open]);

  useEffect(() => {
    generation.current += 1;
    setSelectedIds([]);
    setFailures([]);
    setProgress("");
    setRole("user");
    setMembers([]);
    setUsers([]);
    setSaving(false);
    void load();
    return () => {
      generation.current += 1;
    };
  }, [load]);

  const availableUsers = useMemo(() => {
    const ids = new Set(members.map((member) => member.user_id));
    return users.filter((user) => !ids.has(user.id));
  }, [members, users]);

  const grant = async () => {
    if (!agentId || !selectedIds.length || saving) return;
    const current = generation.current;
    setSaving(true);
    setFailures([]);
    const result = await shareWithPeople(
      selectedIds,
      (id) => agentsApi.grantMember(agentId, id, role),
      {
        onProgress: (done, total) => {
          if (current === generation.current)
            setProgress(`已处理 ${done} / ${total} 人`);
        },
      },
    );
    if (current !== generation.current) return;
    setSelectedIds(result.failed.map((item) => item.userId));
    setFailures(
      result.failed.map((item) => ({
        ...item,
        name: userIdentityLabel(
          users.find((user) => user.id === item.userId) ?? {},
        ),
      })),
    );
    try {
      if (result.succeeded.length) {
        message.success(`已向 ${result.succeeded.length} 人授权`);
        try {
          await onChanged();
        } catch {
          message.error("授权已保存，但智能体列表刷新失败，请重新加载列表");
        }
      }
      await load();
    } finally {
      if (current === generation.current) setSaving(false);
    }
  };

  const revoke = async (userId: string) => {
    if (!agentId) return;
    setSaving(true);
    try {
      await agentsApi.revokeMember(agentId, userId);
      await load();
      await onChanged();
      message.success("已收回智能体权限");
    } catch {
      message.error("收回权限失败，请重试");
    } finally {
      setSaving(false);
    }
  };
  const transfer = async (userId: string) => {
    if (!agentId) return;
    setSaving(true);
    try {
      await agentsApi.transferOwner(agentId, userId);
      await onChanged();
      onClose();
    } catch {
      message.error("移交所有权失败，请重试");
    } finally {
      setSaving(false);
    }
  };

  const submitLabel = failures.length
    ? `重试 ${selectedIds.length} 人`
    : `${t("agent.addMember")}${
        selectedIds.length ? `（${selectedIds.length}）` : ""
      }`;

  return (
    <Modal
      title={t("agent.manageMembers")}
      open={open}
      onCancel={onClose}
      closable={!saving}
      maskClosable={!saving}
      keyboard={!saving}
      footer={
        <Button disabled={saving} onClick={onClose}>
          {t("common.close")}
        </Button>
      }
      width={680}
      destroyOnHidden
    >
      <SharingSurface>
        <p className={styles.intro}>
          将智能体分享给同事。仅使用权限不会开放智能体配置，也不会分享你的私人对话、知识和文件。
        </p>
        {loadFailed ? (
          <Alert
            showIcon
            type="error"
            message="成员信息加载失败"
            action={<Button onClick={() => void load()}>重新加载</Button>}
          />
        ) : loading && users.length === 0 ? (
          <Skeleton active paragraph={{ rows: 4 }} />
        ) : (
          <>
            <div className={styles.form}>
              <PeopleMultiSelect
                people={availableUsers}
                selectedIds={selectedIds}
                onChange={(ids) => {
                  setSelectedIds(ids);
                  setFailures([]);
                  setProgress("");
                }}
                disabled={saving || loading}
                label={t("agent.memberUser")}
              />
              <div className={styles.submitRow}>
                <Select
                  aria-label={t("agent.memberRole")}
                  value={role}
                  onChange={setRole}
                  disabled={saving}
                  options={[
                    { value: "user", label: t("agent.accessRole.user") },
                    {
                      value: "collaborator",
                      label: t("agent.accessRole.collaborator"),
                    },
                  ]}
                />
                <Button
                  type="primary"
                  aria-label={submitLabel}
                  loading={saving}
                  disabled={!selectedIds.length || loading}
                  onClick={() => void grant()}
                >
                  {submitLabel}
                </Button>
              </div>
              {role === "collaborator" && (
                <p className={styles.helper}>
                  协作者可以编辑智能体配置。仅需要对话时请选择“使用者”。
                </p>
              )}
              <p className={styles.helper}>
                需要面向未来所有用户开放时，请使用智能体的公开发布流程。
              </p>
              {saving && (
                <div role="status" className={styles.helper}>
                  {progress}
                </div>
              )}
            </div>
            {failures.length > 0 && (
              <Alert
                className={styles.feedback}
                showIcon
                type="warning"
                message={`${failures.length} 人未能授权，成功项已保留`}
                description={
                  <ul>
                    {failures.map((failure) => (
                      <li key={failure.userId}>
                        {failure.name}：{shareFailureText(failure.error)}
                      </li>
                    ))}
                  </ul>
                }
              />
            )}
            <div className={styles.sectionHeading}>
              <span>已有成员</span>
              <span>{members.length} 人</span>
            </div>
            {members.length === 0 ? (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="暂未向其他人分享"
              />
            ) : (
              members.map((member) => (
                <div key={member.user_id} className={styles.memberRow}>
                  <PersonIdentity person={member} />
                  <div className={styles.memberActions}>
                    <Tag>{t(`agent.accessRole.${member.role}`)}</Tag>
                    <Popconfirm
                      title={t("agent.transferOwnerConfirm")}
                      onConfirm={() => transfer(member.user_id)}
                      disabled={saving}
                    >
                      <Button size="small" disabled={saving}>
                        {t("agent.transferOwner")}
                      </Button>
                    </Popconfirm>
                    <Popconfirm
                      title={t("agent.revokeMemberConfirm")}
                      onConfirm={() => revoke(member.user_id)}
                      disabled={saving}
                    >
                      <Button size="small" danger disabled={saving}>
                        {t("agent.revokeMember")}
                      </Button>
                    </Popconfirm>
                  </div>
                </div>
              ))
            )}
          </>
        )}
      </SharingSurface>
    </Modal>
  );
}
