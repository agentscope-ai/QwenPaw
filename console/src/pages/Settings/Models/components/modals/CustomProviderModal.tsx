import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Form, Input, Modal, Select } from "@agentscope-ai/design";
import api from "../../../../../api";
import { useTranslation } from "react-i18next";
import { useAppMessage } from "../../../../../hooks/useAppMessage";
import styles from "../../index.module.less";

// BrowserRouter does not expose a data-router blocker. Listen only while
// this modal is open, without changing the shared history or storing a draft.
type Traversal = Event & {
  navigationType: string;
  destination: { sameDocument: boolean; key: string };
};

interface CustomProviderModalProps {
  open: boolean;
  onClose: () => void;
  onSaved: () => void | Promise<void>;
}

export function CustomProviderModal({
  open,
  onClose,
  onSaved,
}: CustomProviderModalProps) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [saving, setSaving] = useState(false);
  const [form] = Form.useForm();
  const [warnOnBack, setWarnOnBack] = useState(false);
  const browser = window as Window & {
    navigation?: EventTarget & { traverseTo: (key: string) => void };
  };
  const navigation =
    typeof browser.navigation?.traverseTo === "function"
      ? browser.navigation
      : undefined;

  useEffect(() => {
    if (!open) return;
    setSaving(false);
    setWarnOnBack(false);
    form.resetFields();
  }, [form, open]);

  const prompt = useRef<ReturnType<typeof Modal.confirm> | null>(null);
  const changed = useCallback(
    () =>
      form.isFieldsTouched() &&
      (!!form.getFieldValue("id") ||
        !!form.getFieldValue("name") ||
        !!form.getFieldValue("default_base_url") ||
        !!form.getFieldValue("api_key") ||
        form.getFieldValue("chat_model") !== "OpenAIChatModel"),
    [form],
  );
  const confirmLeave = useCallback(
    (leave: () => void) => {
      if (prompt.current) return;
      prompt.current = Modal.confirm({
        title: t("common.discardChangesTitle"),
        content: t("common.discardChangesContent"),
        okText: t("common.discardAndClose"),
        cancelText: t("models.cancel"),
        autoFocusButton: "cancel",
        onCancel: () => {
          prompt.current = null;
        },
        onOk: () => {
          prompt.current = null;
          leave();
        },
      });
    },
    [t],
  );

  useEffect(() => {
    if (!open) return;
    let allowed: string | undefined;
    const traverse = (event: Event) => {
      const { navigationType, destination } = event as Traversal;
      if (
        !navigation ||
        navigationType !== "traverse" ||
        !event.cancelable ||
        !destination.sameDocument ||
        !destination.key ||
        event.defaultPrevented
      )
        return;
      if (allowed === destination.key) {
        allowed = undefined;
        return;
      }
      if (!changed()) return;
      event.preventDefault();
      if (!saving)
        confirmLeave(() => {
          // Two history entries can render the same mounted page.
          onClose();
          allowed = destination.key;
          navigation.traverseTo(destination.key);
        });
    };
    const unload = (event: BeforeUnloadEvent) => {
      if (!changed()) return;
      event.preventDefault();
      event.returnValue = true;
    };
    navigation?.addEventListener("navigate", traverse);
    window.addEventListener("beforeunload", unload);
    return () => {
      navigation?.removeEventListener("navigate", traverse);
      window.removeEventListener("beforeunload", unload);
    };
  }, [open, changed, saving, confirmLeave, onClose, navigation]);

  useEffect(() => {
    if (!open) return;
    return () => {
      prompt.current?.destroy();
      prompt.current = null;
    };
  }, [open]);

  const close = () => {
    if (saving) return;
    if (changed()) confirmLeave(onClose);
    else onClose();
  };
  const handleSave = async () => {
    if (saving) return;
    try {
      setSaving(true);
      const values = await form.validateFields();
      const providerName = values.name.trim();
      await api.createCustomProvider({
        id: values.id.trim(),
        name: providerName,
        default_base_url: values.default_base_url.trim(),
        api_key: values.api_key?.trim() || "",
        chat_model: values.chat_model || "OpenAIChatModel",
      });
      await onSaved();
      message.success(t("models.configurationSaved", { name: providerName }));
      onClose();
    } catch (error) {
      if (error && typeof error === "object" && "errorFields" in error) {
        return;
      }
      // ApiError.message can contain the full response body.
      message.error(t("models.providerCreateFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      title={t("models.addProviderTitle")}
      open={open}
      onCancel={close}
      width={560}
      className={styles.modelManageModal}
      footer={
        <>
          {warnOnBack && (
            <span role="status" className={styles.draftBackWarning}>
              {t("models.draftBackWarning")}
            </span>
          )}
          <div className={styles.modalActionRow}>
            <Button disabled={saving} onClick={close}>
              {t("models.cancel")}
            </Button>
            <Button type="primary" loading={saving} onClick={handleSave}>
              {t("models.save")}
            </Button>
          </div>
        </>
      }
      destroyOnHidden
    >
      <Form
        form={form}
        disabled={saving}
        onValuesChange={() => {
          if (!navigation) setWarnOnBack(changed());
        }}
        layout="vertical"
        style={{ marginTop: 16 }}
        initialValues={{ chat_model: "OpenAIChatModel" }}
      >
        <Form.Item
          name="id"
          label={t("models.providerIdLabel")}
          extra={t("models.providerIdHint")}
          rules={[
            { required: true, message: t("models.providerIdLabel") },
            {
              pattern: /^[a-z][a-z0-9_-]{0,63}$/,
              message: t("models.providerIdHint"),
            },
          ]}
        >
          <Input placeholder={t("models.providerIdPlaceholder")} />
        </Form.Item>

        <Form.Item
          name="name"
          label={t("models.providerNameLabel")}
          rules={[{ required: true, message: t("models.providerNameLabel") }]}
        >
          <Input placeholder={t("models.providerNamePlaceholder")} />
        </Form.Item>

        <Form.Item
          name="default_base_url"
          label={t("models.defaultBaseUrlLabel")}
          rules={[
            {
              required: true,
              message: t("models.pleaseEnterBaseURL"),
            },
            {
              validator: (_: unknown, value?: string) => {
                if (!value?.trim()) return Promise.resolve();
                try {
                  const url = new URL(value.trim());
                  if (!["http:", "https:"].includes(url.protocol)) {
                    throw new Error();
                  }
                  return Promise.resolve();
                } catch {
                  return Promise.reject(
                    new Error(t("models.pleaseEnterValidURL")),
                  );
                }
              },
            },
          ]}
        >
          <Input placeholder={t("models.defaultBaseUrlPlaceholder")} />
        </Form.Item>

        <Form.Item name="api_key" label={t("models.apiKey")}>
          <Input.Password placeholder={t("models.enterApiKeyOptional")} />
        </Form.Item>

        <Form.Item
          name="chat_model"
          label={t("models.protocol")}
          rules={[
            {
              required: true,
              message: t("models.selectProtocol"),
            },
          ]}
        >
          <Select
            options={[
              {
                value: "OpenAIChatModel",
                label: t("models.protocolOpenAI"),
              },
              {
                value: "OpenAIResponseModel",
                label: t("models.protocolOpenAIResponse"),
              },
              {
                value: "AnthropicChatModel",
                label: t("models.protocolAnthropic"),
              },
            ]}
          />
        </Form.Item>
      </Form>
    </Modal>
  );
}
