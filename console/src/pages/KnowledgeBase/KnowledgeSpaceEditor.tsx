import {
  Alert,
  Checkbox,
  Collapse,
  Form,
  Input,
  Modal,
  Select,
  Space,
} from "antd";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  knowledgeSpacesApi,
  type KnowledgeFolder,
  type KnowledgePolicy,
  type KnowledgeSpace,
  type KnowledgeSpaceVisibility,
} from "../../api/modules/knowledge";
import { ApiRequestError } from "../../api/request";

type Props = {
  onClose: () => void;
} & (
  | {
      kind: "space";
      existing?: KnowledgeSpace;
      canOpenEnterprise: boolean;
      onSaved: (space: KnowledgeSpace) => void;
    }
  | {
      kind: "folder";
      existing?: KnowledgeFolder;
      spaceId: string;
      parent: KnowledgeFolder | null;
      onSaved: (folder: KnowledgeFolder) => void;
    }
);

const policyKeys = [
  "allow_reference",
  "allow_download",
  "allow_export",
  "allow_reshare",
] as const;

interface Values extends Partial<KnowledgePolicy> {
  name: string;
  description?: string;
  visibility?: KnowledgeSpaceVisibility;
  restricted?: boolean;
  approve_expansion?: boolean;
  allow_access_request?: boolean;
}

export default function KnowledgeSpaceEditor(props: Props) {
  const { t } = useTranslation();
  const [form] = Form.useForm<Values>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { existing } = props;
  const space = props.kind === "space" ? props.existing : null;
  const folder = props.kind === "folder" ? props.existing : null;
  const isSpace = props.kind === "space";
  const title = isSpace
    ? existing
      ? "editSpace"
      : "newSpace"
    : existing
    ? "editFolder"
    : "newFolder";
  const save = async (values: Values) => {
    setBusy(true);
    setError("");
    const body = {
      name: values.name.trim(),
      allow_reference: values.allow_reference,
      allow_download: values.allow_download,
      allow_export: values.allow_export,
      allow_reshare: values.allow_reshare,
      approve_expansion: values.approve_expansion,
    };
    try {
      if (props.kind === "space") {
        const spaceBody = {
          ...body,
          visibility: values.visibility ?? "restricted",
          description: values.description?.trim(),
          allow_access_request: values.allow_access_request,
        };
        props.onSaved(
          props.existing
            ? await knowledgeSpacesApi.update(props.existing.id, spaceBody)
            : await knowledgeSpacesApi.create(spaceBody),
        );
      } else {
        const folderBody = { ...body, restricted: values.restricted ?? false };
        props.onSaved(
          props.existing
            ? await knowledgeSpacesApi.updateFolder(
                props.spaceId,
                props.existing.id,
                folderBody,
              )
            : await knowledgeSpacesApi.createFolder(props.spaceId, {
                ...folderBody,
                parent_id: props.parent?.id ?? null,
              }),
        );
      }
    } catch (failure) {
      const code =
        failure instanceof ApiRequestError ? failure.rawMessage : null;
      setError(
        t(
          code?.includes("expansion")
            ? "knowledge.space.expansionRequired"
            : "knowledge.actionFailed",
        ),
      );
    } finally {
      setBusy(false);
    }
  };

  const policy =
    existing ??
    (props.kind === "folder"
      ? {
          allow_reference: true,
          allow_download: true,
          allow_export: true,
          allow_reshare: true,
        }
      : {
          allow_reference: true,
          allow_download: false,
          allow_export: false,
          allow_reshare: false,
        });
  return (
    <Modal
      destroyOnHidden
      open
      confirmLoading={busy}
      closable={!busy}
      maskClosable={!busy}
      title={t(`knowledge.space.${title}`)}
      okText={t(existing ? "common.save" : "knowledge.space.create")}
      cancelText={t("common.cancel")}
      onCancel={props.onClose}
      onOk={form.submit}
    >
      <Form<Values>
        form={form}
        layout="vertical"
        disabled={busy}
        initialValues={{
          name: existing?.name ?? "",
          description: space?.description ?? "",
          allow_access_request: space?.allow_access_request ?? false,
          visibility: space?.visibility ?? "restricted",
          restricted: folder?.restricted ?? false,
          ...Object.fromEntries(policyKeys.map((key) => [key, policy?.[key]])),
        }}
        onFinish={(values) => void save(values)}
      >
        {error && <Alert type="error" showIcon message={error} />}
        <Form.Item
          name="name"
          label={t("knowledge.columns.name")}
          rules={[{ required: true, whitespace: true }]}
        >
          <Input maxLength={100} autoFocus />
        </Form.Item>
        {props.kind === "space" ? (
          <Form.Item
            name="visibility"
            label={t("knowledge.columns.visibility")}
          >
            <Select<KnowledgeSpaceVisibility>
              options={[
                { value: "restricted", label: t("knowledge.space.restricted") },
                {
                  value: "enterprise",
                  label: t("knowledge.space.enterprise"),
                  disabled:
                    !props.canOpenEnterprise &&
                    space?.visibility !== "enterprise",
                },
              ]}
            />
          </Form.Item>
        ) : (
          <>
            <p>
              {t("knowledge.space.folderLocation", {
                name: props.parent?.name ?? t("knowledge.space.root"),
              })}
            </p>
            <Form.Item name="restricted" valuePropName="checked">
              <Checkbox>{t("knowledge.space.restrictFolder")}</Checkbox>
            </Form.Item>
          </>
        )}
        <Collapse
          ghost
          items={[
            {
              key: "policy",
              label: t("knowledge.space.advanced"),
              forceRender: true,
              children: (
                <>
                  {isSpace && (
                    <Form.Item
                      name="description"
                      label={t("knowledge.columns.description")}
                    >
                      <Input.TextArea maxLength={1000} rows={2} />
                    </Form.Item>
                  )}
                  <Space direction="vertical" size={0}>
                    {isSpace && (
                      <Form.Item
                        name="allow_access_request"
                        valuePropName="checked"
                      >
                        <Checkbox>{t("knowledge.requests.allow")}</Checkbox>
                      </Form.Item>
                    )}
                    {policyKeys.map((key) => (
                      <Form.Item key={key} name={key} valuePropName="checked">
                        <Checkbox>{t(`knowledge.policy.${key}`)}</Checkbox>
                      </Form.Item>
                    ))}
                    {existing && (
                      <Form.Item
                        name="approve_expansion"
                        valuePropName="checked"
                      >
                        <Checkbox>
                          {t("knowledge.space.approveExpansion")}
                        </Checkbox>
                      </Form.Item>
                    )}
                  </Space>
                </>
              ),
            },
          ]}
        />
      </Form>
    </Modal>
  );
}
