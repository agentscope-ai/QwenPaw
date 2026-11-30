import { Alert, Form, Input, Modal } from "antd";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type KnowledgeGroup,
} from "../../../api/modules/knowledge";
import { useUserGroupMutation } from "./userGroupOperations";

export default function UserGroupEditor({
  group,
  onClose,
  onSaved,
}: {
  group: KnowledgeGroup | null;
  onClose: () => void;
  onSaved: (group: KnowledgeGroup) => void;
}) {
  const { t } = useTranslation();
  const [form] = Form.useForm<{ name: string }>();
  const { busy, error, run } = useUserGroupMutation();
  const save = ({ name }: { name: string }) =>
    void run(
      () =>
        group
          ? knowledgeSpacesApi.updateGroup(group.id, name.trim())
          : knowledgeSpacesApi.createGroup(name.trim()),
      onSaved,
    );
  return (
    <Modal
      open
      title={
        group
          ? t("userGroups.rename", "重命名用户组")
          : t("userGroups.create", "创建用户组")
      }
      onCancel={() => !busy && onClose()}
      onOk={() => form.submit()}
      confirmLoading={busy}
      closable={!busy}
      maskClosable={!busy}
      cancelButtonProps={{ disabled: busy }}
      okText={t("common.save", "保存")}
      cancelText={t("common.cancel", "取消")}
    >
      <p>
        {t(
          "userGroups.nameHint",
          "使用清晰的团队或业务名称。用户组用于批量分配知识权限，不改变用户的平台角色。",
        )}
      </p>
      <Form
        form={form}
        layout="vertical"
        initialValues={{ name: group?.name ?? "" }}
        onFinish={save}
      >
        <Form.Item
          label={t("userGroups.name", "用户组名称")}
          name="name"
          rules={[
            {
              required: true,
              whitespace: true,
              message: t(
                "userGroups.nameRequired",
                "请输入用户组名称，不能只包含空格。",
              ),
            },
            { max: 128 },
          ]}
        >
          <Input
            maxLength={128}
            disabled={busy}
            autoFocus
            placeholder={t(
              "userGroups.namePlaceholder",
              "例如：产品团队、项目成员",
            )}
          />
        </Form.Item>
      </Form>
      {error && <Alert type="error" showIcon message={error} />}
    </Modal>
  );
}
