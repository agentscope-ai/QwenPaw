import {
  Alert,
  Button,
  Checkbox,
  Empty,
  List,
  Modal,
  Skeleton,
  Space,
  Tag,
} from "antd";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSharingApi,
  type KnowledgeGrant,
} from "../../api/modules/knowledge";
import type { PersonalLibraryDocument } from "../../api/modules/personalLibrary";
import { ApiRequestError } from "../../api/request";
import KnowledgeUserPicker, {
  knowledgeUserLabel,
  VALID_KNOWLEDGE_USER_ID,
  type KnowledgeUserChoice,
} from "./KnowledgeUserPicker";
import styles from "./index.module.less";

interface Props {
  document: PersonalLibraryDocument;
  onClose: () => void;
}

export default function KnowledgeShareDialog({ document, onClose }: Props) {
  const { t } = useTranslation();
  const [grants, setGrants] = useState<KnowledgeGrant[] | null>(null);
  const [recipient, setRecipient] = useState<KnowledgeUserChoice | null>(null);
  const [names, setNames] = useState<Record<string, string>>({});
  const [allowDownload, setAllowDownload] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState("");
  const id = document.id;
  const validRecipient =
    recipient !== null && VALID_KNOWLEDGE_USER_ID.test(recipient.user_id);

  const reload = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const rows = await knowledgeSharingApi.recipients(id, signal);
        if (!signal?.aborted) setGrants(rows.filter((row) => !row.revoked_at));
      } catch {
        if (!signal?.aborted) {
          setGrants([]);
          setFailed(t("knowledge.shareLoadFailed"));
        }
      }
    },
    [id, t],
  );

  useEffect(() => {
    const controller = new AbortController();
    void reload(controller.signal);
    return () => controller.abort();
  }, [reload]);

  const mutate = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setFailed("");
    try {
      await action();
      await reload();
    } catch (error) {
      const details = error instanceof ApiRequestError && error.status === 400;
      setFailed(
        t(details ? "knowledge.invalidRecipient" : "knowledge.actionFailed"),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={t("knowledge.shareTitle", { name: document.name })}
      open
      onCancel={onClose}
      closable={!busy}
      maskClosable={!busy}
      footer={null}
    >
      <p>{t("knowledge.shareVersionHint")}</p>
      <form
        className={styles.form}
        onSubmit={(event) => {
          event.preventDefault();
          if (busy || !validRecipient) return;
          void mutate(async () => {
            await knowledgeSharingApi.grant(
              id,
              recipient.user_id,
              allowDownload,
            );
            setNames((current) => ({
              ...current,
              [recipient.user_id]: recipient.label,
            }));
            setRecipient(null);
            setAllowDownload(false);
          });
        }}
      >
        <KnowledgeUserPicker
          selected={recipient}
          disabled={busy}
          onSelect={setRecipient}
        />
        <Checkbox
          checked={allowDownload}
          disabled={busy}
          onChange={(event) => setAllowDownload(event.target.checked)}
        >
          {t("knowledge.allowDownload")}
        </Checkbox>
        <Button
          type="primary"
          htmlType="submit"
          loading={busy}
          disabled={!validRecipient}
        >
          {t("knowledge.grant")}
        </Button>
      </form>
      {failed && <Alert showIcon type="error" message={failed} />}
      {grants === null ? (
        <Skeleton active paragraph={{ rows: 3 }} />
      ) : (
        <List
          dataSource={grants}
          rowKey="recipient_user_id"
          locale={{
            emptyText: <Empty description={t("knowledge.noGrants")} />,
          }}
          renderItem={(grant) => (
            <List.Item>
              <Space wrap>
                <span>
                  {names[grant.recipient_user_id] ??
                    knowledgeUserLabel({
                      user_id: grant.recipient_user_id,
                      username: grant.username,
                      display_name: grant.display_name,
                    })}
                </span>
                <Tag>
                  {t(
                    grant.allow_download
                      ? "knowledge.downloadAllowed"
                      : "knowledge.previewOnly",
                  )}
                </Tag>
                <Button
                  size="small"
                  danger
                  disabled={busy}
                  onClick={() =>
                    void mutate(() =>
                      knowledgeSharingApi.revoke(id, grant.recipient_user_id),
                    )
                  }
                >
                  {t("knowledge.revoke")}
                </Button>
              </Space>
            </List.Item>
          )}
        />
      )}
    </Modal>
  );
}
