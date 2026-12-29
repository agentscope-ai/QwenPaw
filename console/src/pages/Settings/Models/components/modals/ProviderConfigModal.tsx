import { ChatGPTAccountPanel } from "../cards/ChatGPTAccountPanel";
import { OAuthConfirmModal } from "@/pages/Chat/ModelSelector/OAuthConfirmModal";
import { SharedModal } from "@/components/interaction/SharedModal";
import { Switch } from "antd";
import { useState, useEffect, useMemo, useRef } from "react";
import type { KeyboardEvent, ReactNode, UIEvent } from "react";
import {
  Modal,
  Form,
  Input,
  Button,
  Select,
  Radio,
} from "@agentscope-ai/design";
import { useAppMessage } from "../../../../../hooks/useAppMessage";
import {
  Plug as ApiOutlined,
  X as CloseOutlined,
  ChevronDown as DownOutlined,
  ChevronRight as RightOutlined,
} from "lucide-react";
import type {
  ActiveModelsInfo,
  BaseUrlOption,
  ProviderConfigRequest,
} from "../../../../../api/types";
import api from "../../../../../api";
import { useTranslation } from "react-i18next";
import { getLocalizedTestConnectionMessage } from "./testConnectionMessage";
import { getValidApiKeyPrefixes } from "../../apiKeyValidation";
import styles from "../../index.module.less";
import { ProviderConnectionFields } from "./ProviderConnectionFields";
import { ProviderApiKeyLink } from "../ProviderApiKeyLink";

interface ProviderConfigFormValues
  extends Omit<
    ProviderConfigRequest,
    "generate_kwargs" | "custom_headers" | "auth_mode"
  > {
  generate_kwargs_text?: string;
}

interface HeaderEntry {
  key: string;
  value: string;
}

interface JsonCodeEditorProps {
  value?: string;
  onChange?: (value: string) => void;
  placeholder?: string;
  rows?: number;
}

function highlightJson(text: string): ReactNode[] {
  const tokens: ReactNode[] = [];
  const pattern =
    /("(?:\\.|[^"\\])*")(\s*:)?|\btrue\b|\bfalse\b|\bnull\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[{}[\],:]/g;

  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = pattern.exec(text)) !== null) {
    const [token, stringToken, keySuffix] = match;

    if (match.index > lastIndex) {
      tokens.push(text.slice(lastIndex, match.index));
    }

    if (stringToken) {
      tokens.push(
        <span
          key={`${match.index}-${token}`}
          className={
            keySuffix ? styles.jsonEditorTokenKey : styles.jsonEditorTokenString
          }
        >
          {token}
        </span>,
      );
    } else if (token === "true" || token === "false") {
      tokens.push(
        <span
          key={`${match.index}-${token}`}
          className={styles.jsonEditorTokenBoolean}
        >
          {token}
        </span>,
      );
    } else if (token === "null") {
      tokens.push(
        <span
          key={`${match.index}-${token}`}
          className={styles.jsonEditorTokenNull}
        >
          {token}
        </span>,
      );
    } else if (/^-?\d/.test(token)) {
      tokens.push(
        <span
          key={`${match.index}-${token}`}
          className={styles.jsonEditorTokenNumber}
        >
          {token}
        </span>,
      );
    } else {
      tokens.push(
        <span
          key={`${match.index}-${token}`}
          className={styles.jsonEditorTokenPunctuation}
        >
          {token}
        </span>,
      );
    }

    lastIndex = match.index + token.length;
  }

  if (lastIndex < text.length) {
    tokens.push(text.slice(lastIndex));
  }

  return tokens;
}

function JsonCodeEditor({
  value = "",
  onChange,
  placeholder,
  rows = 8,
}: JsonCodeEditorProps) {
  const indentUnit = "  ";
  const highlightRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const handleScroll = (event: UIEvent<HTMLTextAreaElement>) => {
    if (!highlightRef.current) {
      return;
    }

    highlightRef.current.scrollTop = event.currentTarget.scrollTop;
    highlightRef.current.scrollLeft = event.currentTarget.scrollLeft;
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Tab") {
      return;
    }

    event.preventDefault();

    const textarea = event.currentTarget;
    const selectionStart = textarea.selectionStart;
    const selectionEnd = textarea.selectionEnd;
    const hasSelection = selectionStart !== selectionEnd;
    const selectedText = value.slice(selectionStart, selectionEnd);

    if (!hasSelection || !selectedText.includes("\n")) {
      if (event.shiftKey) {
        const lineStart = value.lastIndexOf("\n", selectionStart - 1) + 1;
        const linePrefix = value.slice(lineStart, selectionStart);

        if (!linePrefix.endsWith(indentUnit)) {
          return;
        }

        const nextValue =
          value.slice(0, selectionStart - indentUnit.length) +
          value.slice(selectionStart);

        onChange?.(nextValue);

        requestAnimationFrame(() => {
          textareaRef.current?.setSelectionRange(
            selectionStart - indentUnit.length,
            selectionStart - indentUnit.length,
          );
        });
        return;
      }

      const nextValue =
        value.slice(0, selectionStart) + indentUnit + value.slice(selectionEnd);

      onChange?.(nextValue);

      requestAnimationFrame(() => {
        const nextCursor = selectionStart + indentUnit.length;
        textareaRef.current?.setSelectionRange(nextCursor, nextCursor);
      });
      return;
    }

    const lineStart = value.lastIndexOf("\n", selectionStart - 1) + 1;
    const block = value.slice(lineStart, selectionEnd);
    const lines = block.split("\n");

    if (event.shiftKey) {
      const updatedLines = lines.map((line) =>
        line.startsWith(indentUnit) ? line.slice(indentUnit.length) : line,
      );
      const removedFromFirstLine = lines[0].startsWith(indentUnit)
        ? indentUnit.length
        : 0;
      const removedTotal = lines.reduce(
        (total, line) =>
          total + (line.startsWith(indentUnit) ? indentUnit.length : 0),
        0,
      );
      const nextValue =
        value.slice(0, lineStart) +
        updatedLines.join("\n") +
        value.slice(selectionEnd);

      onChange?.(nextValue);

      requestAnimationFrame(() => {
        textareaRef.current?.setSelectionRange(
          selectionStart - removedFromFirstLine,
          selectionEnd - removedTotal,
        );
      });
      return;
    }

    const updatedLines = lines.map((line) => `${indentUnit}${line}`);
    const nextValue =
      value.slice(0, lineStart) +
      updatedLines.join("\n") +
      value.slice(selectionEnd);

    onChange?.(nextValue);

    requestAnimationFrame(() => {
      textareaRef.current?.setSelectionRange(
        selectionStart + indentUnit.length,
        selectionEnd + indentUnit.length * lines.length,
      );
    });
  };

  return (
    <div className={styles.jsonEditorContainer}>
      <div
        ref={highlightRef}
        aria-hidden="true"
        className={styles.jsonEditorHighlight}
      >
        {value ? highlightJson(value) : placeholder}
        {!value && <span>{"\n"}</span>}
      </div>
      <textarea
        ref={textareaRef}
        rows={rows}
        value={value}
        onChange={(event) => onChange?.(event.target.value)}
        onKeyDown={handleKeyDown}
        onScroll={handleScroll}
        placeholder={placeholder}
        spellCheck={false}
        className={styles.jsonEditorTextarea}
      />
    </div>
  );
}

interface ProviderConfigModalProps {
  provider: {
    enabled?: boolean;
    supports_oauth?: boolean;
    id: string;
    name: string;
    api_key?: string;
    api_key_prefix?: string;
    require_api_key?: boolean;
    api_key_prefixes?: string[];
    base_url?: string;
    is_custom: boolean;
    freeze_url: boolean;
    chat_model: string;
    support_connection_check: boolean;
    generate_kwargs: Record<string, unknown>;
    custom_headers?: Record<string, string>;
    auth_mode?: "api_key" | "auth_token";
    meta?: Record<string, unknown>;
  };
  activeModels: ActiveModelsInfo | null;
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
}

export function ProviderConfigModal({
  provider,
  activeModels,
  open,
  onClose,
  onSaved,
}: ProviderConfigModalProps) {
  const { t } = useTranslation();
  const subscription = provider.id === "openai-chatgpt";
  const providerName = subscription
    ? t("models.providerVariants.chatgpt")
    : provider.name;
  const [oauthOpen, setOAuthOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [formDirty, setFormDirty] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [form] = Form.useForm<ProviderConfigFormValues>();
  const { message } = useAppMessage();
  const [authMode, setAuthMode] = useState<"api_key" | "auth_token">(
    provider.auth_mode ?? "api_key",
  );
  const [customHeaders, setCustomHeaders] = useState<HeaderEntry[]>(
    Object.entries(provider.custom_headers ?? {}).map(([key, value]) => ({
      key,
      value,
    })),
  );
  const selectedChatModel = Form.useWatch("chat_model", form);
  const canEditBaseUrl = !provider.freeze_url;
  const defaultChatModel =
    provider.chat_model || (provider.is_custom ? "OpenAIChatModel" : undefined);

  const baseUrlOptions = useMemo<BaseUrlOption[]>(() => {
    const raw = provider.meta?.base_url_options;
    if (!Array.isArray(raw)) return [];
    return raw.flatMap((item) => {
      if (
        item &&
        typeof item === "object" &&
        typeof (item as BaseUrlOption).label === "string" &&
        typeof (item as BaseUrlOption).value === "string"
      ) {
        return [item as BaseUrlOption];
      }
      return [];
    });
  }, [provider.meta]);

  const useBaseUrlSelect = canEditBaseUrl && baseUrlOptions.length > 0;

  const parseGenerateConfig = (value?: string) => {
    const trimmed = value?.trim();
    if (!trimmed) {
      return undefined;
    }

    let parsed: unknown;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      throw new Error(t("models.generateConfigInvalidJson"));
    }

    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error(t("models.generateConfigMustBeObject"));
    }

    return parsed as Record<string, unknown>;
  };

  const effectiveChatModel = useMemo(() => {
    if (!provider.is_custom) {
      return provider.chat_model;
    }
    return selectedChatModel || provider.chat_model || "OpenAIChatModel";
  }, [provider.chat_model, provider.is_custom, selectedChatModel]);

  const isAnthropicProvider = useMemo(
    () =>
      provider.id === "anthropic" ||
      provider.chat_model === "AnthropicChatModel" ||
      effectiveChatModel === "AnthropicChatModel",
    [provider.id, provider.chat_model, effectiveChatModel],
  );

  const validApiKeyPrefixes = useMemo(
    () => getValidApiKeyPrefixes(provider),
    [provider],
  );

  const apiKeyPlaceholder = useMemo(() => {
    if (provider.api_key) {
      return t("models.leaveBlankKeep");
    }
    if (validApiKeyPrefixes.length > 0) {
      return t("models.enterApiKey", {
        prefix: validApiKeyPrefixes.join(", "),
      });
    }
    return t(
      provider.require_api_key
        ? "models.enterApiKeyRequired"
        : "models.enterApiKeyOptional",
    );
  }, [provider.api_key, provider.require_api_key, validApiKeyPrefixes, t]);

  const apiKeyLabel =
    isAnthropicProvider && authMode === "auth_token"
      ? t("models.authModeAuthToken")
      : t("models.apiKey");

  const baseUrlExtra = useMemo(() => {
    if (!canEditBaseUrl) {
      return undefined;
    }
    if (useBaseUrlSelect) {
      return t("models.selectBaseURLHint");
    }
    if (provider.id === "azure-openai") {
      return t("models.azureEndpointHint");
    }
    if (provider.id === "anthropic") {
      return t("models.anthropicEndpointHint");
    }
    if (provider.id === "openai") {
      return t("models.openAIEndpoint");
    }
    if (provider.id === "opencode") {
      return t("models.openAICompatibleEndpoint");
    }
    if (provider.id === "ollama") {
      return t("models.ollamaEndpointHint");
    }
    if (provider.id === "lmstudio") {
      return t("models.lmstudioEndpointHint");
    }
    if (provider.is_custom) {
      return effectiveChatModel === "AnthropicChatModel"
        ? t("models.anthropicEndpointHint")
        : t("models.openAICompatibleEndpoint");
    }
    return undefined;
  }, [
    canEditBaseUrl,
    useBaseUrlSelect,
    provider.id,
    provider.is_custom,
    effectiveChatModel,
    t,
  ]);

  const baseUrlPlaceholder = useMemo(() => {
    if (!canEditBaseUrl) {
      return "";
    }
    if (provider.id === "azure-openai") {
      return "https://<resource>.openai.azure.com/openai/v1";
    }
    if (provider.id === "anthropic") {
      return "https://api.anthropic.com";
    }
    if (provider.id === "openai") {
      return "https://api.openai.com/v1";
    }
    if (provider.id === "opencode") {
      return "https://opencode.ai/zen/v1";
    }
    if (provider.id === "ollama") {
      return "http://localhost:11434";
    }
    if (provider.id === "lmstudio") {
      return "http://localhost:1234/v1";
    }
    if (provider.is_custom && effectiveChatModel === "AnthropicChatModel") {
      return "https://api.anthropic.com";
    }
    return "https://api.example.com";
  }, [canEditBaseUrl, provider.id, provider.is_custom, effectiveChatModel]);

  // Sync form when modal opens or provider data changes
  useEffect(() => {
    if (open) {
      setOAuthOpen(false);
      form.setFieldsValue({
        enabled: provider.enabled !== false,
        api_key: undefined,
        name: provider.name,
        base_url: provider.base_url || undefined,
        chat_model: defaultChatModel,
        generate_kwargs_text:
          provider.generate_kwargs &&
          Object.keys(provider.generate_kwargs).length > 0
            ? JSON.stringify(provider.generate_kwargs, null, 2)
            : undefined,
      });
      setAdvancedOpen(false);
      setFormDirty(false);
      setAuthMode(provider.auth_mode ?? "api_key");
      setCustomHeaders(
        Object.entries(provider.custom_headers ?? {}).map(([key, value]) => ({
          key,
          value,
        })),
      );
    }
  }, [provider, form, open, defaultChatModel]);

  const requestClose = () => {
    if (saving || testing) return;
    if (!formDirty) {
      onClose();
      return;
    }
    Modal.confirm({
      centered: true,
      title: t("common.discardChangesTitle"),
      content: t("common.discardChangesContent"),
      okText: t("common.discardAndClose"),
      cancelText: t("models.cancel"),
      autoFocusButton: "cancel",
      onOk: onClose,
    });
  };
  const submit = async () => {
    try {
      const values = await form.validateFields();
      setSaving(true);
      if (subscription) {
        await api.configureProvider(provider.id, { enabled: values.enabled });
        await onSaved();
        setFormDirty(false);
        onClose();
        return;
      }
      const generateConfig = parseGenerateConfig(values.generate_kwargs_text);

      // Validate connection before saving
      // For local providers, we might skip this or just check if models exist (which the backend does)
      if (values.enabled !== false && provider.support_connection_check) {
        const testHeaders = customHeaders
          .filter((h) => h.key.trim())
          .reduce<Record<string, string>>((acc, h) => {
            acc[h.key.trim()] = h.value;
            return acc;
          }, {});
        const result = await api.testProviderConnection(provider.id, {
          api_key: values.api_key,
          base_url: values.base_url,
          chat_model: values.chat_model,
          custom_headers: testHeaders,
          auth_mode: isAnthropicProvider ? authMode : undefined,
        });

        if (!result.success) {
          message.error(getLocalizedTestConnectionMessage(result, t));
          // For built-in providers, we want to enforce valid config before saving
          return;
        }
      }

      const headersObj = customHeaders
        .filter((h) => h.key.trim())
        .reduce<Record<string, string>>((acc, h) => {
          acc[h.key.trim()] = h.value;
          return acc;
        }, {});

      await api.configureProvider(provider.id, {
        enabled: values.enabled,
        api_key: values.api_key,
        name: provider.is_custom ? values.name?.trim() : undefined,
        base_url: values.base_url,
        chat_model: values.chat_model,
        generate_kwargs: provider.chat_model ? generateConfig ?? {} : undefined,
        custom_headers: headersObj,
        auth_mode: isAnthropicProvider ? authMode : undefined,
      });

      await onSaved();
      setFormDirty(false);
      onClose();
      message.success(
        t("models.configurationSaved", {
          name: (provider.is_custom && values.name?.trim()) || provider.name,
        }),
      );
    } catch (error) {
      if (error && typeof error === "object" && "errorFields" in error) return;
      const errMsg =
        error instanceof Error ? error.message : t("models.failedToSaveConfig");
      message.error(errMsg);
    } finally {
      setSaving(false);
    }
  };

  const handleSubmit = () => {
    if (provider.enabled !== false && form.getFieldValue("enabled") === false) {
      Modal.confirm({
        title: t("models.disableBtn") + " · " + providerName,
        content: t("models.disableImpact"),
        cancelText: t("models.cancel"),
        okText: t("models.disableBtn"),
        autoFocusButton: "cancel",
        okButtonProps: { danger: true },
        onOk: submit,
      });
    } else void submit();
  };
  const handleTest = async () => {
    setTesting(true);
    try {
      const values = await form.validateFields([
        "api_key",
        "base_url",
        "chat_model",
      ]);
      const testHeaders = customHeaders
        .filter((h) => h.key.trim())
        .reduce<Record<string, string>>((acc, h) => {
          acc[h.key.trim()] = h.value;
          return acc;
        }, {});
      const result = await api.testProviderConnection(provider.id, {
        api_key: values.api_key,
        base_url: values.base_url,
        chat_model: values.chat_model,
        custom_headers: testHeaders,
        auth_mode: isAnthropicProvider ? authMode : undefined,
      });
      if (result.success) {
        message.success(getLocalizedTestConnectionMessage(result, t));
      } else {
        message.warning(getLocalizedTestConnectionMessage(result, t));
      }
    } catch (error) {
      if (error && typeof error === "object" && "errorFields" in error) return;
      const errMsg =
        error instanceof Error
          ? error.message
          : t("models.testConnectionError");
      message.error(errMsg);
    } finally {
      setTesting(false);
    }
  };

  const isActiveLlmProvider =
    activeModels?.active_llm?.provider_id === provider.id;

  const handleRevoke = () => {
    const confirmContent = isActiveLlmProvider
      ? t("confirmation.clearActiveProviderKeyHint", { name: provider.name })
      : t("models.revokeConfirmSimple", { name: provider.name });

    Modal.confirm({
      className: styles.modelConfirmModal,
      title: t("confirmation.clearLocalKey"),
      content: confirmContent,
      okText: t("confirmation.clearLocalKey"),
      okButtonProps: { danger: true },
      autoFocusButton: "cancel",
      cancelText: t("models.cancel"),
      onOk: async () => {
        try {
          await api.configureProvider(provider.id, { api_key: "" });
          await onSaved();
          onClose();
          message.success(
            t("confirmation.localKeyCleared", { name: provider.name }),
          );
        } catch (error) {
          const errMsg =
            error instanceof Error ? error.message : t("models.failedToRevoke");
          message.error(errMsg);
          throw error;
        }
      },
    });
  };

  return (
    <SharedModal
      width={provider.is_custom || subscription ? 680 : 568}
      className={styles.modelManageModal}
      title={t("models.configureProvider", { name: providerName })}
      open={open}
      onCancel={requestClose}
      footer={
        <div className={styles.modalFooter}>
          <div className={styles.modalFooterLeft}>
            {provider.api_key && (
              <Button
                danger
                disabled={saving || testing}
                onClick={handleRevoke}
              >
                {t("confirmation.clearLocalKey")}
              </Button>
            )}
          </div>
          <div className={styles.modalFooterRight}>
            {provider.support_connection_check && (
              <Button
                icon={<ApiOutlined size="1em" />}
                disabled={saving}
                onClick={handleTest}
                loading={testing}
              >
                {t("models.testConnection")}
              </Button>
            )}
            <Button disabled={saving || testing} onClick={requestClose}>
              {t("models.cancel")}
            </Button>
            <Button
              type="primary"
              loading={saving}
              disabled={!formDirty || testing}
              onClick={handleSubmit}
            >
              {t("models.save")}
            </Button>
          </div>
        </div>
      }
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{
          enabled: provider.enabled !== false,
          name: provider.name,
          base_url: provider.base_url || undefined,
          chat_model: defaultChatModel,
          generate_kwargs_text:
            provider.generate_kwargs &&
            Object.keys(provider.generate_kwargs).length > 0
              ? JSON.stringify(provider.generate_kwargs, null, 2)
              : undefined,
        }}
        onValuesChange={() => setFormDirty(true)}
      >
        <Form.Item
          name="enabled"
          className={styles.enabledRow}
          label={
            <span>
              {t("models.providerEnabled")}
              <small
                style={{
                  display: "block",
                  fontWeight: 400,
                  color: "var(--app-text-secondary)",
                }}
              >
                {t("models.savedOnSubmit")}
              </small>
            </span>
          }
          valuePropName="checked"
        >
          <Switch />
        </Form.Item>
        {provider.is_custom && (
          <Form.Item
            name="name"
            label={t("models.providerNameLabel")}
            rules={[
              {
                required: true,
                whitespace: true,
                message: t("models.providerNameLabel"),
              },
            ]}
          >
            <Input placeholder={t("models.providerNamePlaceholder")} />
          </Form.Item>
        )}

        {provider.is_custom && (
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
              disabled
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
        )}

        <ProviderConnectionFields
          canEditBaseUrl={canEditBaseUrl}
          baseUrlOptions={baseUrlOptions}
          baseUrlExtra={baseUrlExtra}
          baseUrlPlaceholder={baseUrlPlaceholder}
          apiKeyLabel={
            <span>
              {apiKeyLabel}
              {provider.api_key && ` · ${t("models.cardStatus.configured")}`}
              <ProviderApiKeyLink url={provider.meta?.api_key_url} />
            </span>
          }
          apiKeyPlaceholder={apiKeyPlaceholder}
          validApiKeyPrefixes={validApiKeyPrefixes}
          authMode={authMode}
          credentialField={
            subscription && open ? (
              <ChatGPTAccountPanel provider={provider} onSaved={onSaved} />
            ) : undefined
          }
        />
        {provider.supports_oauth && (
          <Form.Item>
            <Button onClick={() => setOAuthOpen(true)}>
              {t("modelSelector.oauthTitle", { provider: providerName })}
            </Button>
          </Form.Item>
        )}

        {!subscription && (
          <div className={styles.advancedConfigSection}>
            <button
              type="button"
              className={styles.advancedConfigToggle}
              aria-expanded={advancedOpen}
              onClick={() => setAdvancedOpen((prev) => !prev)}
            >
              <span className={styles.advancedConfigToggleLabel}>
                {advancedOpen ? (
                  <DownOutlined size="1em" />
                ) : (
                  <RightOutlined size="1em" />
                )}
                {t("models.advancedConfig")}
              </span>
            </button>

            {/* Anthropic auth mode selector */}
            {isAnthropicProvider && advancedOpen && (
              <Form.Item label={t("models.authMode")}>
                <Radio.Group
                  value={authMode}
                  onChange={(e) => {
                    setAuthMode(e.target.value);
                    setFormDirty(true);
                  }}
                >
                  <Radio value="api_key">{t("models.authModeApiKey")}</Radio>
                  <Radio value="auth_token">
                    {t("models.authModeAuthToken")}
                  </Radio>
                </Radio.Group>
              </Form.Item>
            )}

            {/* Custom Headers editor */}
            {advancedOpen && (
              <Form.Item
                label={t("models.customHeaders")}
                extra={t("models.customHeadersHint")}
              >
                <div className={styles.customHeadersSection}>
                  {customHeaders.map((header, index) => (
                    <div key={index} className={styles.customHeaderRow}>
                      <Input
                        className={styles.customHeaderKey}
                        placeholder={t("models.customHeaderKey")}
                        value={header.key}
                        onChange={(e) => {
                          const next = [...customHeaders];
                          next[index] = {
                            ...next[index],
                            key: e.target.value,
                          };
                          setCustomHeaders(next);
                          setFormDirty(true);
                        }}
                      />
                      <Input
                        className={styles.customHeaderValue}
                        placeholder={t("models.customHeaderValue")}
                        value={header.value}
                        onChange={(e) => {
                          const next = [...customHeaders];
                          next[index] = {
                            ...next[index],
                            value: e.target.value,
                          };
                          setCustomHeaders(next);
                          setFormDirty(true);
                        }}
                      />
                      <CloseOutlined
                        size="1em"
                        className={styles.customHeaderDelete}
                        onClick={() => {
                          setCustomHeaders(
                            customHeaders.filter((_, i) => i !== index),
                          );
                          setFormDirty(true);
                        }}
                      />
                    </div>
                  ))}
                  <button
                    type="button"
                    className={styles.addHeaderBtn}
                    onClick={() => {
                      setCustomHeaders([
                        ...customHeaders,
                        { key: "", value: "" },
                      ]);
                      setFormDirty(true);
                    }}
                  >
                    {t("models.addHeader")}
                  </button>
                </div>
              </Form.Item>
            )}

            <Form.Item
              hidden={!advancedOpen || !provider.chat_model}
              name="generate_kwargs_text"
              label={t("models.generateConfig")}
              extra={t("models.generateConfigHint")}
              rules={[
                {
                  validator: (_: unknown, value?: string) => {
                    try {
                      parseGenerateConfig(value);
                      return Promise.resolve();
                    } catch (error) {
                      return Promise.reject(
                        error instanceof Error
                          ? error
                          : new Error(t("models.generateConfigInvalidJson")),
                      );
                    }
                  },
                },
              ]}
            >
              <JsonCodeEditor
                rows={8}
                placeholder={`Example:\n{\n  "extra_body": {\n    "enable_thinking": false\n  },\n  "max_tokens": 2048\n}`}
              />
            </Form.Item>
          </div>
        )}
      </Form>
      {provider.supports_oauth && (
        <OAuthConfirmModal
          open={open && oauthOpen}
          providerId={provider.id}
          providerName={providerName}
          onCancel={() => setOAuthOpen(false)}
          onSuccess={() => {
            setOAuthOpen(false);
            void onSaved();
          }}
        />
      )}
    </SharedModal>
  );
}
