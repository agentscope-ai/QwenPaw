import { useState } from "react";
import { Button, Form, Input, Modal } from "@agentscope-ai/design";
import { Select } from "antd";
import type { ProviderInfo } from "../../../../../api/types/provider";
import api from "../../../../../api";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../../../../hooks/useAppMessage";
import { getIsConfigured } from "../../utils";

interface QuickAddModelModalProps {
  open: boolean;
  providers: ProviderInfo[];
  onClose: () => void;
  onSaved: () => void;
}

export function QuickAddModelModal({
  open,
  providers,
  onClose,
  onSaved,
}: QuickAddModelModalProps) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const [selectedProviderId, setSelectedProviderId] = useState<
    string | undefined
  >(undefined);

  // Reuse the canonical getIsConfigured logic so filtering stays consistent
  // with the rest of the Models page (P1 review item from zhaozhuang521).
  const configuredProviders = providers.filter(getIsConfigured);

  const handleAdd = async () => {
    console.log("QAM_ENTER");
    try {
      const values = await form.validateFields();
      console.log(
        "QAM_VALUES",
        JSON.stringify(values),
        "spid=" + String(selectedProviderId),
      );
      const id = (values.id ?? "").trim();
      const name = values.name?.trim() || id;

      if (!selectedProviderId) {
        console.log("QAM_NO_PROVIDER");
        message.error(t("models.quickAddNoProvider"));
        return;
      }

      // Backend also rejects whitespace-only IDs; guard here for a snappy UX.
      if (!id) {
        console.log("QAM_NO_ID");
        message.error(t("models.modelIdRequired"));
        return;
      }

      const existing = [
        ...(configuredProviders.find((p) => p.id === selectedProviderId)
          ?.models ?? []),
        ...(configuredProviders.find((p) => p.id === selectedProviderId)
          ?.extra_models ?? []),
      ];
      if (existing.some((m) => m.id === id)) {
        message.warning(t("models.quickAddModelExists", { id }));
        return;
      }

      console.log("QAM_BEFORE_ADD", selectedProviderId, id, name);
      setSaving(true);
      await api.addModel(selectedProviderId, { id, name });
      message.success(t("models.quickAddSaved", { name }));
      form.resetFields();
      onSaved();
      onClose();
    } catch (error) {
      console.log(
        "QAM_CATCH",
        error && typeof error === "object" && "errorFields" in error
          ? JSON.stringify(
              (error as { errorFields?: unknown }).errorFields,
            ).slice(0, 1000)
          : String(error),
      );
      if (error && typeof error === "object" && "errorFields" in error) return;
      message.error(t("models.quickAddFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={t("models.quickAddTitle")}
      open={open}
      onCancel={onClose}
      footer={null}
      width={480}
    >
      <Form form={form} layout="vertical" style={{ marginTop: 16 }}>
        <Form.Item
          name="providerId"
          label={t("models.quickAddSelectProvider")}
          rules={[
            { required: true, message: t("models.quickAddSelectProvider") },
          ]}
        >
          <Select
            placeholder={
              configuredProviders.length > 0
                ? t("models.quickAddSelectProvider")
                : t("models.quickAddNoProvider")
            }
            options={configuredProviders.map((p) => ({
              value: p.id,
              label: p.name,
            }))}
            onChange={(v) => setSelectedProviderId(v)}
          />
        </Form.Item>
        <Form.Item
          name="id"
          label={t("models.quickAddModelId")}
          rules={[
            { required: true, message: t("models.modelIdLabel") },
            {
              validator: async (_rule, value: string) => {
                const v = (value ?? "").trim();
                if (!v) throw new Error(t("models.modelIdRequired"));
              },
            },
          ]}
        >
          <Input placeholder={t("models.quickAddModelIdPlaceholder")} />
        </Form.Item>
        <Form.Item name="name" label={t("models.quickAddModelName")}>
          <Input placeholder={t("models.quickAddModelNamePlaceholder")} />
        </Form.Item>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <Button onClick={onClose}>{t("models.cancel")}</Button>
          <Button
            type="primary"
            loading={saving}
            disabled={!selectedProviderId}
            onClick={handleAdd}
          >
            {t("models.quickAddAddModel")}
          </Button>
        </div>
      </Form>
    </Modal>
  );
}
