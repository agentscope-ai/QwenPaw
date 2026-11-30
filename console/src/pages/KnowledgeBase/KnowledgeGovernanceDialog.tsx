import {
  Alert,
  Button,
  Form,
  List,
  Modal,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Tabs,
} from "antd";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type KnowledgeCreationMode,
  type KnowledgeCreator,
} from "../../api/modules/knowledge";
import KnowledgeUserPicker, {
  type KnowledgeUserChoice,
} from "./KnowledgeUserPicker";
import KnowledgeManagerRecovery from "./KnowledgeManagerRecovery";
import { useKnowledgeData } from "./knowledgeNavigation";
import styles from "./index.module.less";

export default function KnowledgeGovernanceDialog({
  onClose,
  onChanged,
}: {
  onClose: () => void;
  onChanged: () => void;
}) {
  const { t } = useTranslation();
  const [tab, setTab] = useState("creators");
  const [revision, setRevision] = useState(0);
  const [creatorUser, setCreatorUser] = useState<KnowledgeUserChoice | null>(
    null,
  );
  const [creatorGroup, setCreatorGroup] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const groups = useKnowledgeData(
    "groups",
    revision,
    knowledgeSpacesApi.groups,
  );
  const policy = useKnowledgeData(
    tab === "creators" ? "creators" : null,
    revision,
    knowledgeSpacesApi.creationPolicy,
  );
  const groupOptions =
    groups?.data?.items.map((group) => ({
      value: group.id,
      label: group.name,
    })) ?? [];

  const change = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setFailed(false);
    try {
      await action();
      setRevision((value) => value + 1);
      onChanged();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };

  const saveCreator = async () => {
    if (creatorUser)
      await knowledgeSpacesApi.setCreator("user", creatorUser.user_id, true);
    else if (creatorGroup)
      await knowledgeSpacesApi.setCreator("group", creatorGroup, true);
    setCreatorUser(null);
    setCreatorGroup(undefined);
  };

  return (
    <Modal
      title={t("enterpriseManagement.rules", "建库与管理规则")}
      open
      width={600}
      onCancel={onClose}
      footer={null}
      closable={!busy}
      maskClosable={!busy}
    >
      {(failed || Boolean(groups?.error) || Boolean(policy?.error)) && (
        <Alert showIcon type="error" message={t("knowledge.actionFailed")} />
      )}
      <Tabs
        activeKey={tab}
        onChange={setTab}
        items={[
          {
            key: "creators",
            label: t("knowledge.governance.creators"),
            children: policy?.data ? (
              <>
                <p>{t("knowledge.governance.creatorsHint")}</p>
                <Select<KnowledgeCreationMode>
                  aria-label={t("knowledge.governance.creators")}
                  value={policy.data.creation_mode}
                  disabled={busy}
                  options={["all_members", "selected"].map((mode) => ({
                    value: mode as KnowledgeCreationMode,
                    label: t(`knowledge.governance.${mode}`),
                  }))}
                  onChange={(mode) =>
                    void change(() => knowledgeSpacesApi.setCreationMode(mode))
                  }
                />
                {policy.data.creation_mode === "selected" && (
                  <>
                    <Form
                      className={styles.form}
                      onFinish={() => void change(saveCreator)}
                    >
                      <KnowledgeUserPicker
                        selected={creatorUser}
                        disabled={busy || !!creatorGroup}
                        onSelect={setCreatorUser}
                      />
                      <Select<string>
                        allowClear
                        value={creatorGroup}
                        disabled={busy || !!creatorUser}
                        aria-label={t("knowledge.governance.selectGroup")}
                        placeholder={t("knowledge.governance.selectGroup")}
                        className={styles.userPicker}
                        options={groupOptions}
                        onChange={setCreatorGroup}
                      />
                      <Button
                        htmlType="submit"
                        type="primary"
                        loading={busy}
                        disabled={!creatorUser && !creatorGroup}
                      >
                        {t("enterpriseManagement.grantCreation", "授予建库资格")}
                      </Button>
                    </Form>
                    <List<KnowledgeCreator>
                      rowKey={(item) =>
                        `${item.principal_type}:${item.principal_id}`
                      }
                      dataSource={policy.data.items}
                      renderItem={(item) => (
                        <List.Item>
                          <Space>
                            {item.display_name ||
                              t("knowledge.space.unnamedPrincipal")}
                          </Space>
                          <Popconfirm
                            title={t("knowledge.space.revokeGrant")}
                            onConfirm={() =>
                              change(() =>
                                knowledgeSpacesApi.setCreator(
                                  item.principal_type,
                                  item.principal_id,
                                  false,
                                ),
                              )
                            }
                          >
                            <Button size="small" danger disabled={busy}>
                              {t("knowledge.revoke")}
                            </Button>
                          </Popconfirm>
                        </List.Item>
                      )}
                    />
                  </>
                )}
              </>
            ) : (
              !policy?.error && <Skeleton active />
            ),
          },
          {
            key: "recover",
            label: t("knowledge.recovery.title"),
            children: tab === "recover" ? <KnowledgeManagerRecovery /> : null,
          },
        ]}
      />
    </Modal>
  );
}
