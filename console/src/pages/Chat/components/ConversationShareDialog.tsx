import { Alert, Button, Empty, Modal, Skeleton, Tag } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { chatApi } from "../../../api/modules/chat";
import { ApiRequestError } from "../../../api/request";
import type {
  ConversationMember,
  ConversationShareCandidate,
} from "../../../api/types/chat";
import { useAppMessage } from "../../../hooks/useAppMessage";
import PeopleMultiSelect, {
  PersonIdentity,
} from "../../../components/Sharing/PeopleMultiSelect";
import { SharingSurface } from "../../../components/Sharing/SharingSurface";
import {
  shareWithPeople,
  shareFailureText,
  type ShareFailure,
} from "../../../components/Sharing/shareBatch";
import { userIdentityLabel } from "../../../utils/userDisplay";
import styles from "../../../components/Sharing/SharePeople.module.less";

interface Props {
  open: boolean;
  chatId: string | null;
  onClose: () => void;
}

function isPrivateKnowledgeError(error: unknown): boolean {
  return (
    error instanceof ApiRequestError &&
    error.status === 409 &&
    error.detail === "conversation_contains_private_knowledge"
  );
}

export default function ConversationShareDialog({
  open,
  chatId,
  onClose,
}: Props) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [members, setMembers] = useState<ConversationMember[]>([]);
  const [candidates, setCandidates] = useState<ConversationShareCandidate[]>(
    [],
  );
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [privateKnowledge, setPrivateKnowledge] = useState(false);
  const [failures, setFailures] = useState<
    Array<ShareFailure & { name: string }>
  >([]);
  const [progress, setProgress] = useState("");
  const generation = useRef(0);

  const load = useCallback(async () => {
    if (!chatId || !open) return;
    const current = generation.current;
    setLoading(true);
    setLoadFailed(false);
    try {
      const [nextMembers, nextCandidates] = await Promise.all([
        chatApi.listConversationMembers(chatId),
        chatApi
          .listConversationShareCandidates(chatId)
          .catch((error: unknown) => {
            if (isPrivateKnowledgeError(error)) return null;
            throw error;
          }),
      ]);
      if (current !== generation.current) return;
      setMembers(nextMembers);
      setCandidates(nextCandidates ?? []);
      setPrivateKnowledge(nextCandidates === null);
    } catch {
      if (current === generation.current) setLoadFailed(true);
    } finally {
      if (current === generation.current) setLoading(false);
    }
  }, [chatId, open]);

  useEffect(() => {
    generation.current += 1;
    setMembers([]);
    setCandidates([]);
    setSelectedIds([]);
    setFailures([]);
    setPrivateKnowledge(false);
    setProgress("");
    setSaving(false);
    void load();
    return () => {
      generation.current += 1;
    };
  }, [load]);

  const add = async () => {
    if (!chatId || !selectedIds.length || saving) return;
    const current = generation.current;
    setSaving(true);
    setFailures([]);
    const result = await shareWithPeople(
      selectedIds,
      (id) => chatApi.addConversationViewer(chatId, id),
      {
        onProgress: (done, total) => {
          if (current === generation.current)
            setProgress(`已处理 ${done} / ${total} 人`);
        },
        stopOnError: isPrivateKnowledgeError,
      },
    );
    if (current !== generation.current) return;
    if (result.succeeded.length)
      message.success(`已添加 ${result.succeeded.length} 位会话查看者`);
    const becamePrivate = result.failed.some((item) =>
      isPrivateKnowledgeError(item.error),
    );
    setSelectedIds(
      becamePrivate ? [] : result.failed.map((item) => item.userId),
    );
    setFailures(
      becamePrivate
        ? []
        : result.failed.map((item) => ({
            ...item,
            name: userIdentityLabel(
              candidates.find((person) => person.user_id === item.userId) ?? {},
            ),
          })),
    );
    await load();
    if (current === generation.current) {
      if (becamePrivate) {
        setPrivateKnowledge(true);
        setCandidates([]);
      }
      setSaving(false);
    }
  };

  const remove = async (userId: string) => {
    if (!chatId) return;
    setSaving(true);
    try {
      await chatApi.removeConversationViewer(chatId, userId);
      await load();
      message.success("已移除会话查看者");
    } catch {
      message.error("移除会话查看者失败，请重试");
    } finally {
      setSaving(false);
    }
  };

  const submitLabel = failures.length
    ? `重试 ${selectedIds.length} 人`
    : `添加查看者${selectedIds.length ? `（${selectedIds.length}）` : ""}`;

  return (
    <Modal
      open={open}
      title="分享会话"
      onCancel={onClose}
      footer={
        <Button onClick={onClose} disabled={saving}>
          完成
        </Button>
      }
      width={640}
      closable={!saving}
      maskClosable={!saving}
      keyboard={!saving}
      destroyOnHidden
    >
      <SharingSurface>
        <p className={styles.intro}>
          邀请同事只读查看此对话。查看者不能继续提问、修改或转交权限，引用资料仍遵守原授权。
        </p>
        {loading && members.length === 0 && !privateKnowledge ? (
          <Skeleton active paragraph={{ rows: 4 }} />
        ) : loadFailed ? (
          <Alert
            showIcon
            type="error"
            message="会话分享信息加载失败"
            action={<Button onClick={() => void load()}>重新加载</Button>}
          />
        ) : (
          <>
            {privateKnowledge ? (
              <Alert
                type="warning"
                showIcon
                message={t("chat.conversationContainsPrivateKnowledge")}
              />
            ) : (
              <div className={styles.form}>
                <PeopleMultiSelect
                  people={candidates.map((person) => ({
                    ...person,
                    id: person.user_id,
                  }))}
                  selectedIds={selectedIds}
                  onChange={(ids) => {
                    setSelectedIds(ids);
                    setFailures([]);
                    setProgress("");
                  }}
                  disabled={saving || loading}
                />
                <div className={styles.submitRow}>
                  <Tag>仅查看</Tag>
                  <Button
                    type="primary"
                    aria-label={submitLabel}
                    loading={saving}
                    disabled={!selectedIds.length || loading}
                    onClick={() => void add()}
                  >
                    {submitLabel}
                  </Button>
                </div>
                <p className={styles.helper}>
                  这里只列出同时具备此智能体与引用资料权限的用户。
                </p>
                {saving && (
                  <div role="status" className={styles.helper}>
                    {progress}
                  </div>
                )}
              </div>
            )}
            {failures.length > 0 && (
              <Alert
                className={styles.feedback}
                showIcon
                type="warning"
                message={`${failures.length} 人未能添加，成功项已保留`}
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
              <span>已有查看者</span>
              <span>{members.length} 人</span>
            </div>
            {members.length === 0 ? (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="暂无查看者"
              />
            ) : (
              members.map((member) => (
                <div key={member.user_id} className={styles.memberRow}>
                  <PersonIdentity person={member} />
                  <div className={styles.memberActions}>
                    <Tag>仅查看</Tag>
                    <Button
                      aria-label="移除"
                      danger
                      disabled={saving}
                      onClick={() => void remove(member.user_id)}
                    >
                      移除
                    </Button>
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
