import {
  Alert,
  Button,
  Empty,
  List,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Skeleton,
  Space,
  Tag,
} from "antd";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type KnowledgeGroup,
  type KnowledgePrincipalGrant,
  type KnowledgePrincipalType,
  type KnowledgeSpaceRole,
} from "../../api/modules/knowledge";
import KnowledgeUserPicker, {
  type KnowledgeUserChoice,
} from "./KnowledgeUserPicker";
import styles from "./index.module.less";

interface Props {
  spaceId: string;
  folderId: string | null;
  name: string;
  onClose: () => void;
  onChanged: () => void;
}

export default function KnowledgeAccessDialog({
  spaceId,
  folderId,
  name,
  onClose,
  onChanged,
}: Props) {
  const { t } = useTranslation();
  const [items, setItems] = useState<KnowledgePrincipalGrant[] | null>(null);
  const [groups, setGroups] = useState<KnowledgeGroup[]>([]);
  const [subject, setSubject] = useState<KnowledgePrincipalType>("user");
  const [user, setUser] = useState<KnowledgeUserChoice | null>(null);
  const [groupId, setGroupId] = useState<string>();
  const [role, setRole] = useState<KnowledgeSpaceRole>("viewer");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const id = subject === "user" ? user?.user_id : groupId;
  const candidates = useCallback(
    async (query: string, signal: AbortSignal) => {
      const { items } = await knowledgeSpacesApi.candidates(
        spaceId,
        query,
        signal,
      );
      return items.map((item) => ({
        user_id: item.id,
        username: item.display_name || t("knowledge.space.unnamedPrincipal"),
        display_name: item.display_name,
      }));
    },
    [spaceId, t],
  );

  useEffect(() => {
    const controller = new AbortController();
    void knowledgeSpacesApi
      .members(spaceId, folderId, controller.signal)
      .then(({ items }) => {
        if (!controller.signal.aborted) setItems(items);
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setItems(null);
        setError(t("knowledge.loadMembersFailed"));
      });
    return () => controller.abort();
  }, [spaceId, folderId, revision, t]);

  useEffect(() => {
    if (subject !== "group") return;
    const controller = new AbortController();
    void knowledgeSpacesApi
      .groups(controller.signal)
      .then(({ items }) => {
        if (!controller.signal.aborted) setGroups(items);
      })
      .catch(() => {
        if (!controller.signal.aborted) setGroups([]);
      });
    return () => controller.abort();
  }, [subject]);

  const change = async (operation: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await operation();
      setRevision((value) => value + 1);
      onChanged();
    } catch {
      setError(t("knowledge.actionFailed"));
    } finally {
      setBusy(false);
    }
  };
  const roles: KnowledgeSpaceRole[] = ["viewer", "contributor", "editor"];
  if (!folderId && subject === "user") roles.push("manager");
  return (
    <Modal
      open
      title={t("knowledge.space.accessTitle", { name })}
      footer={null}
      onCancel={onClose}
      closable={!busy}
      maskClosable={!busy}
    >
      <p>
        {t(
          folderId
            ? "knowledge.space.folderGrantHint"
            : "knowledge.space.spaceGrantHint",
        )}
      </p>
      <form
        className={styles.form}
        onSubmit={(event) => {
          event.preventDefault();
          if (!id || busy) return;
          void change(async () => {
            await knowledgeSpacesApi.grant(
              spaceId,
              folderId,
              subject,
              id,
              role,
            );
            setUser(null);
            setGroupId(undefined);
          });
        }}
      >
        <Segmented<KnowledgePrincipalType>
          disabled={busy}
          value={subject}
          options={[
            { value: "user", label: t("knowledge.space.person") },
            { value: "group", label: t("knowledge.space.group") },
          ]}
          onChange={(choice) => {
            setSubject(choice);
            if (choice === "group" && role === "manager") setRole("viewer");
          }}
        />
        {subject === "user" ? (
          <KnowledgeUserPicker
            selected={user}
            disabled={busy}
            onSelect={setUser}
            searchCandidates={candidates}
          />
        ) : (
          <Select<string>
            className={styles.userPicker}
            aria-label={t("knowledge.space.group")}
            placeholder={t("knowledge.space.group")}
            value={groupId}
            showSearch
            optionFilterProp="label"
            disabled={busy}
            options={groups.map((group) => ({
              value: group.id,
              label: group.name,
            }))}
            onChange={setGroupId}
          />
        )}
        <Select<KnowledgeSpaceRole>
          aria-label={t("knowledge.role")}
          value={role}
          disabled={busy}
          options={roles.map((value) => ({
            value,
            label: t(`knowledge.space.roles.${value}`),
          }))}
          onChange={setRole}
        />
        <Button htmlType="submit" type="primary" loading={busy} disabled={!id}>
          {t("knowledge.saveMember")}
        </Button>
      </form>
      {error && <Alert type="error" showIcon message={error} />}
      {items === null ? (
        !error && <Skeleton active />
      ) : (
        <List
          dataSource={items}
          rowKey={(item) => `${item.principal_type}:${item.principal_id}`}
          locale={{
            emptyText: <Empty description={t("knowledge.space.noGrants")} />,
          }}
          renderItem={(item) => {
            const label =
              item.display_name ||
              item.name ||
              item.username ||
              t("knowledge.space.unnamedPrincipal");
            return (
              <List.Item>
                <Space wrap>
                  <Button
                    type="link"
                    disabled={busy}
                    onClick={() => {
                      setRole(item.role);
                      setSubject(item.principal_type);
                      if (item.principal_type === "user")
                        setUser({ user_id: item.principal_id, label });
                      else setGroupId(item.principal_id);
                    }}
                  >
                    {label}
                  </Button>
                  <Tag>{t(`knowledge.space.roles.${item.role}`)}</Tag>
                </Space>
                <Popconfirm
                  title={t("knowledge.space.revokeGrant")}
                  onConfirm={() =>
                    change(() =>
                      knowledgeSpacesApi.revoke(
                        spaceId,
                        folderId,
                        item.principal_type,
                        item.principal_id,
                      ),
                    )
                  }
                >
                  <Button danger size="small" disabled={busy}>
                    {t("knowledge.revoke")}
                  </Button>
                </Popconfirm>
              </List.Item>
            );
          }}
        />
      )}
    </Modal>
  );
}
