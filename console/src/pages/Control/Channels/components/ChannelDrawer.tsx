import {
  reserveCatalog,
  releaseCatalog,
  useCatalogBusy,
} from "../../../Settings/PluginManager/pluginOperations";
import { InputNumber } from "@/components/interaction/LocalizedInputNumber";
import { SettingsField } from "@/components/interaction/SettingsField";
import { NumberStepper } from "@/components/interaction/NumberStepper";
import { NumberSlider } from "@/components/interaction/NumberSlider";
import { useAutoSave } from "@/hooks/useAutoSave";
import { SettingsDrawer as Drawer } from "@/components/interaction/SettingsDrawer";
import { Form, Input, Switch, Button, Select } from "@agentscope-ai/design";
import { useAppMessage } from "../../../../hooks/useAppMessage";
import { Alert, Collapse, ConfigProvider } from "antd";
import { Link as LinkOutlined } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { FormInstance } from "antd";
import { getChannelLabel, isLoopbackHost, type ChannelKey } from "./constants";
import { QrcodeAuthBlock } from "./QrcodeAuthBlock";
import type { ChannelQrcodeCustody } from "./useChannelQrcode";
import {
  channelApi,
  type ChannelSchema,
  type ChannelAuthProvenance,
  type ChannelSaveJob,
} from "../../../../api/modules/channel";
import styles from "../index.module.less";
import { useAgentStore } from "../../../../stores/agentStore";
import { openExternalLink } from "../../../../utils/openExternalLink";
import { pluginErrorMessage } from "@/utils/pluginError";
import { useSettingsSearchSurface } from "@/pages/SettingsCenter/SettingsSearchRequest";
import {
  captureChannelSaveJob,
  normalizeChannelSubmitValues,
} from "./channelConfig";
import {
  resumePendingPluginInstalls,
  runPluginInstall,
} from "@/pages/Settings/PluginManager/dependencyUpgrade";

const CHANNELS_WITH_ACCESS_CONTROL: ChannelKey[] = [
  "telegram",
  "dingtalk",
  "discord",
  "feishu",
  "wecom",
  "mattermost",
  "matrix",
  "wechat",
  "imessage",
  "onebot",
  "qq",
  "mqtt",
  "xiaoyi",
  "yuanbao",
  "slack",
];

// Doc EN URLs per channel (anchors on https://qwenpaw.agentscope.io/docs/channels)
const CHANNEL_DOC_EN_URLS: Partial<Record<ChannelKey, string>> = {
  dingtalk:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=en#DingTalk-recommended",
  feishu: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#Feishu-Lark",
  imessage:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=en#iMessage-macOS-only",
  discord: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#Discord",
  qq: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#QQ",
  telegram: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#Telegram",
  mqtt: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#MQTT",
  mattermost: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#Mattermost",
  matrix: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#Matrix",
  sip: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#SIP",
  wecom:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=en#WeCom-WeChat-Work",
  wechat:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=en#WeChat-Personal-iLink",
  xiaoyi:
    "https://developer.huawei.com/consumer/cn/doc/service/openclaw-0000002518410344",
  yuanbao: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#Yuanbao",
  onebot:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=en#OneBot-v11-NapCat--QQ-full-protocol",
  slack: "https://qwenpaw.agentscope.io/docs/channels/?lang=en#Slack",
};

// Doc ZH URLs per channel (anchors on https://qwenpaw.agentscope.io/docs/channels)
const CHANNEL_DOC_ZH_URLS: Partial<Record<ChannelKey, string>> = {
  dingtalk: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#钉钉推荐",
  feishu: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#飞书",
  imessage:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#iMessage仅-macOS",
  discord: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#Discord",
  qq: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#QQ",
  telegram: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#Telegram",
  mqtt: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#MQTT",
  mattermost: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#Mattermost",
  matrix: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#Matrix",
  sip: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#SIP",
  wecom: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#企业微信",
  wechat: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#微信个人iLink",
  xiaoyi:
    "https://developer.huawei.com/consumer/cn/doc/service/openclaw-0000002518410344",
  yuanbao:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#腾讯元宝Yuanbao",
  onebot:
    "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#OneBot-v11NapCat--QQ-完整协议",
  slack: "https://qwenpaw.agentscope.io/docs/channels/?lang=zh#Slack",
};

const TWILIO_CONSOLE_URL = "https://console.twilio.com";

const BASE_FIELDS = [
  "enabled",
  "bot_prefix",
  "show_tool_calls",
  "show_tool_results",
  "tool_call_max_length",
  "tool_result_max_length",
  "show_thinking",
  "isBuiltin",
];

// Resolve a plugin-provided localized text (a plain string or a
// locale->string dict) against the given UI language, with graceful
// fallback so a missing locale never renders blank. Long codes ("zh-CN")
// and short codes ("zh") are matched on either side via prefix matching.
// Priority: exact locale -> short code -> prefix match (short<->long) ->
// English -> Chinese -> first non-empty value.
function resolveLocalized(value: unknown, lang: string): string {
  if (value == null) return "";
  if (typeof value === "string") return value;
  if (typeof value !== "object") return String(value);

  const dict = value as Record<string, string>;
  const locale = lang || "en";
  const short = locale.split("-")[0].toLowerCase();
  // Prefix match so UI short code "zh" hits dict long key "zh-CN"
  // (and vice versa), regardless of which style the plugin used.
  const prefixKey = Object.keys(dict).find(
    (k) => k.split("-")[0].toLowerCase() === short && !!dict[k],
  );

  const exactMatch = dict[locale];
  const shortMatch = dict[short];
  const prefixMatch = prefixKey ? dict[prefixKey] : undefined;
  const englishFallback = dict["en-US"] || dict["en"];
  const chineseFallback = dict["zh-CN"] || dict["zh"];
  const anyNonEmpty = Object.values(dict).find((v) => !!v);

  return (
    exactMatch ||
    shortMatch ||
    prefixMatch ||
    englishFallback ||
    chineseFallback ||
    anyNonEmpty ||
    ""
  );
}

interface ChannelDrawerProps {
  open: boolean;
  activeKey: ChannelKey | null;
  activeLabel: string;
  form: FormInstance<Record<string, unknown>>;
  saving: boolean;
  initialValues: Record<string, unknown> | undefined;
  isBuiltin: boolean;
  channelSchema?: ChannelSchema;
  channelSchemaLoading?: boolean;
  onRuntimeChange?: () => void | Promise<void>;
  onClose: () => void;
  onSubmit: (
    values: Record<string, unknown>,
  ) => void | boolean | Promise<void | boolean>;
  onSubmitSnapshot?: (job: ChannelSaveJob) => Promise<void | boolean>;
}

export function ChannelDrawer({
  open,
  activeKey,
  activeLabel,
  saving,
  form,
  initialValues,
  isBuiltin,
  channelSchema,
  channelSchemaLoading,
  onClose,
  onSubmit,
  onSubmitSnapshot,
  onRuntimeChange,
}: ChannelDrawerProps) {
  const { t, i18n } = useTranslation();
  const searchRequest = useSettingsSearchSurface("channels", open);
  const [saveFailed, setSaveFailed] = useState(false);
  const [repairing, setRepairing] = useState(false);
  const pluginBusy = useCatalogBusy();
  const pluginId =
    channelSchema?.plugin_id ||
    channelSchema?.update?.source.replace(/^bundled:/, "") ||
    "";
  const [updating, setUpdating] = useState(false);
  const optionalConfigured = Form.useWatch(
    (values: Record<string, unknown>) =>
      ["encrypt_key", "verification_token", "media_dir"].some((name) =>
        Boolean(values[name]),
      ),
    form,
  );
  const [expandedSections, setExpandedSections] = useState<string[]>([]);
  useEffect(() => {
    if (open)
      setExpandedSections(
        searchRequest?.surface === "channel"
          ? ["advanced"]
          : activeKey === "console"
          ? ["presentation"]
          : [],
      );
  }, [open, activeKey, searchRequest]);
  const disclosureProps = {
    activeKey: expandedSections,
    onChange: (keys: string | string[]) =>
      setExpandedSections(Array.isArray(keys) ? keys : [keys]),
  };
  const { selectedAgent, agents } = useAgentStore();
  const agentId = selectedAgent || "default";
  const formRevision = useRef(0);
  const scopeGeneration = useRef(0);
  const authorization = useRef<{
    provenance: ChannelAuthProvenance;
    fields: string[];
    receipt: { credentials?: Record<string, unknown> };
    custody: ChannelQrcodeCustody;
  }>();
  const pendingValidation = useRef<Promise<boolean>>();
  useEffect(() => setSaveFailed(false), [activeKey, agentId, open]);
  const invalidateScope = useCallback(() => {
    scopeGeneration.current += 1;
    formRevision.current += 1;
    authorization.current?.custody.cancel();
    authorization.current = undefined;
    pendingValidation.current = undefined;
  }, []);
  useLayoutEffect(invalidateScope, [agentId, activeKey, open, invalidateScope]);
  useLayoutEffect(() => {
    const unsubscribe = useAgentStore.subscribe((next, previous) => {
      if (next.selectedAgent !== previous.selectedAgent) invalidateScope();
    });
    return () => {
      unsubscribe();
      invalidateScope();
    };
  }, [invalidateScope]);
  const currentAgent = agents.find((a) => a.id === selectedAgent);
  const defaultMediaDir = currentAgent?.workspace_dir
    ? `${currentAgent.workspace_dir}/media`
    : "~/.qwenpaw/media";
  const currentLang = i18n.language?.startsWith("zh") ? "zh" : "en";
  const qrcodeAuthProps = {
    available:
      !channelSchemaLoading &&
      (channelSchema?.qrcode_available ??
        !["running", "stopping"].includes(channelSchema?.availability ?? "")),
    unavailableText:
      !channelSchemaLoading && channelSchema?.availability === "missing_code"
        ? t("channels.qrcodeInstallRequired")
        : undefined,
  };
  const label = activeKey ? getChannelLabel(activeKey, t) : activeLabel;
  const { message } = useAppMessage();
  useEffect(
    () =>
      resumePendingPluginInstalls(
        t,
        () => onRuntimeChange?.(),
        (error) => message.error(error.message),
      ),
    [agentId, message, onRuntimeChange, t],
  );
  const formInitialValues: Record<string, unknown> = {
    ...(activeKey !== "console" ? { no_text_debounce: true } : {}),
    ...(activeKey === "feishu" ? { ignore_mention_all: false } : {}),
    ...(activeKey === "sip" ? { sip_mode: "dev", sip_transport: "UDP" } : {}),
    ...(activeKey === "mqtt" ? { transport: "tcp", qos: "2" } : {}),
    ...initialValues,
  };
  const matrixAuthMethod = Form.useWatch("auth_method", form);
  const isMatrixPasswordAuth = matrixAuthMethod === "password";
  const feishuDomain = (Form.useWatch("domain", form) as string) || "feishu";
  const showToolCalls = Form.useWatch("show_tool_calls", form) ?? true;
  const showToolResults = Form.useWatch("show_tool_results", form) ?? true;
  const streamingEnabled = Form.useWatch("streaming_enabled", form) ?? false;
  const onebotMediaBase64 = Form.useWatch("media_base64", form) ?? false;
  const onebotWsHost = (Form.useWatch("ws_host", form) as string) ?? "";
  // The backend falls back to loopback when ws_host is blank, and rejects
  // every connection on a network-reachable host until a token is set.
  const onebotTokenRequired = !isLoopbackHost(
    onebotWsHost.trim() || "127.0.0.1",
  );

  // Parent calls form.setFieldsValue() before the Form mounts, which wins over
  // initialValues. Re-apply auth_method after open so the dropdown is correct.
  useEffect(() => {
    if (!open || activeKey !== "matrix") return;
    const pw = initialValues?.password;
    if (typeof pw === "string" && pw.trim().length > 0) {
      form.setFieldsValue({ auth_method: "password" });
    }
  }, [open, activeKey, initialValues, form]);

  // ── Access control fields (shared across multiple channels) ──────────────

  const renderAccessControlFields = () => (
    <>
      <SettingsField
        name="access_control_dm"
        data-settings-target="channels.accessControlDm"
        label={t("channels.accessControlDm")}
        valuePropName="checked"
        tooltip={t("channels.accessControlDmTooltip")}
      >
        <Switch />
      </SettingsField>
      <SettingsField
        name="access_control_group"
        data-settings-target="channels.accessControlGroup"
        label={t("channels.accessControlGroup")}
        valuePropName="checked"
        tooltip={t("channels.accessControlGroupTooltip")}
      >
        <Switch />
      </SettingsField>
      <SettingsField
        name="require_mention"
        data-settings-target="channels.requireMention"
        label={t("channels.requireMention")}
        valuePropName="checked"
        tooltip={t("channels.requireMentionTooltip")}
      >
        <Switch />
      </SettingsField>
    </>
  );

  // ── Builtin channel-specific fields ─────────────────────────────────────

  const renderKnownChannelFields = (key: ChannelKey) => {
    switch (key) {
      case "matrix":
        return (
          <>
            <Form.Item
              name="homeserver"
              label={t("channels.fieldHomeserverURL")}
              rules={[{ required: true }]}
            >
              <Input placeholder="https://matrix.org" />
            </Form.Item>
            <SettingsField
              name="user_id"
              label={t("channels.userId")}
              tooltip={t("channels.matrixUserHelp")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.userId"),
                  }),
                },
              ]}
            >
              <Input placeholder="@bot:matrix.org" />
            </SettingsField>
            <Form.Item
              name="auth_method"
              label={t("channels.fieldAuthMethod")}
              initialValue="token"
            >
              <Select
                options={[
                  { value: "token", label: t("channels.fieldAccessToken") },
                  { value: "password", label: t("channels.fieldPassword") },
                ]}
              />
            </Form.Item>
            <Form.Item
              name="access_token"
              label={t("channels.fieldAccessToken")}
              rules={[
                {
                  required: !isMatrixPasswordAuth,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldAccessToken"),
                  }),
                },
              ]}
              hidden={isMatrixPasswordAuth}
            >
              <Input.Password placeholder="syt_..." />
            </Form.Item>
            <Form.Item
              name="password"
              label={t("channels.fieldPassword")}
              rules={[
                {
                  required: isMatrixPasswordAuth,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldPassword"),
                  }),
                },
              ]}
              hidden={!isMatrixPasswordAuth}
            >
              <Input.Password placeholder={t("channels.fieldPassword")} />
            </Form.Item>
            <SettingsField
              name="encryption"
              label={t("channels.fieldEnableEndtoEndEncryption")}
              tooltip={t("channels.matrixEncryptionHelp")}
              valuePropName="checked"
              hidden={!isMatrixPasswordAuth}
            >
              <Switch />
            </SettingsField>
            <SettingsField
              name="device_name"
              label={t("channels.fieldDeviceName")}
              tooltip={t("channels.matrixDeviceHelp")}
            >
              <Input placeholder="qwenpaw-worker" />
            </SettingsField>
            <SettingsField
              name="dm_disabled"
              label={t("channels.dmDisabled")}
              valuePropName="checked"
              tooltip={t("channels.dmDisabledTooltip")}
            >
              <Switch />
            </SettingsField>
            <SettingsField
              name="group_disabled"
              label={t("channels.groupDisabled")}
              valuePropName="checked"
              tooltip={t("channels.groupDisabledTooltip")}
            >
              <Switch />
            </SettingsField>
            <SettingsField
              name="share_session_in_group"
              label={t("channels.shareSessionInGroup")}
              valuePropName="checked"
              tooltip={t("channels.shareSessionInGroupTooltip")}
            >
              <Switch />
            </SettingsField>
          </>
        );

      case "imessage":
        return (
          <>
            <Form.Item
              name="db_path"
              label={t("channels.fieldDBPath")}
              rules={[
                { required: true, message: t("channels.pleaseInputDbPath") },
              ]}
            >
              <Input placeholder="~/Library/Messages/chat.db" />
            </Form.Item>
            <Form.Item
              name="poll_sec"
              label={t("channels.fieldPollIntervalsec")}
              rules={[
                {
                  required: true,
                  message: t("channels.pleaseInputPollInterval"),
                },
              ]}
            >
              <InputNumber min={0.1} step={0.1} style={{ width: "100%" }} />
            </Form.Item>
          </>
        );

      case "discord":
        return (
          <>
            <Form.Item
              name="bot_token"
              label={t("channels.wechatBotToken")}
              rules={[{ required: true }]}
            >
              <Input.Password placeholder={t("channels.discordBotToken")} />
            </Form.Item>
            <Form.Item name="http_proxy" label={t("channels.fieldHTTPProxy")}>
              <Input placeholder="http://127.0.0.1:18118" />
            </Form.Item>
            <Form.Item
              name="http_proxy_auth"
              label={t("channels.fieldHTTPProxyAuth")}
            >
              <Input placeholder="user:password" />
            </Form.Item>
            <SettingsField
              name="accept_bot_messages"
              label={t("channels.acceptBotMessages")}
              valuePropName="checked"
              tooltip={t("channels.acceptBotMessagesTooltip")}
            >
              <Switch />
            </SettingsField>
            <Form.Item name="media_dir" label={t("channels.wechatMediaDir")}>
              <Input placeholder={defaultMediaDir} />
            </Form.Item>
          </>
        );

      case "dingtalk":
        return (
          <>
            <p className={styles.setupNote}>
              {t("channels.dingtalkSetupGuide")}
            </p>
            <QrcodeAuthBlock
              {...qrcodeAuthProps}
              agentId={agentId}
              label={t("channels.dingtalkScanAuth")}
              buttonText={t("channels.dingtalkGetQrcode")}
              imageAlt="DingTalk QR Code"
              hintText={t("channels.dingtalkScanHint")}
              channel="dingtalk"
              successStatus="success"
              successCredentialKey="client_id"
              pollInterval={5000}
              onSuccess={(credentials, provenance, custody) => {
                acceptCredentials(
                  {
                    client_id: credentials.client_id,
                    client_secret: credentials.client_secret,
                  },
                  provenance,
                  custody,
                );
                message.success(t("channels.dingtalkAuthSuccess"));
              }}
              onError={(type) => {
                if (type === "expired") {
                  message.warning(t("channels.dingtalkQrcodeExpired"));
                } else {
                  message.error(t("channels.dingtalkQrcodeFailed"));
                }
              }}
            />
            <Collapse
              {...disclosureProps}
              ghost
              className={styles.channelDisclosure}
              items={[
                {
                  key: "credentials",
                  label: t("channels.manualCredentials", "Manual credentials"),
                  forceRender: true,
                  children: (
                    <div className={styles.presentationGrid}>
                      <Form.Item
                        name="client_id"
                        label={t("channels.fieldClientID")}
                        rules={[{ required: true }]}
                      >
                        <Input placeholder="dingxxxxx" />
                      </Form.Item>
                      <Form.Item
                        name="client_secret"
                        label={t("channels.fieldClientSecret")}
                        rules={[{ required: true }]}
                      >
                        <Input.Password />
                      </Form.Item>
                    </div>
                  ),
                },
                {
                  key: "delivery",
                  label: t("channels.deliverySettings", "Delivery options"),
                  forceRender: true,
                  children: (
                    <div className={styles.presentationGrid}>
                      <SettingsField
                        name="message_type"
                        label={t("channels.fieldMessageType")}
                        tooltip={t("channels.messageTypeHelp")}
                      >
                        <Select
                          options={[
                            { label: "markdown", value: "markdown" },
                            { label: "card", value: "card" },
                          ]}
                        />
                      </SettingsField>
                      <SettingsField
                        name="cron_message_type"
                        label={t("channels.fieldCronMessageType")}
                        tooltip={t("channels.scheduledMessageTypeHelp")}
                      >
                        <Select
                          options={[
                            { label: "markdown", value: "markdown" },
                            { label: "card", value: "card" },
                          ]}
                        />
                      </SettingsField>
                      <Form.Item
                        noStyle
                        shouldUpdate={(prev, cur) =>
                          prev.message_type !== cur.message_type ||
                          prev.cron_message_type !== cur.cron_message_type
                        }
                      >
                        {({ getFieldValue }) => {
                          const needsCard =
                            getFieldValue("message_type") === "card" ||
                            getFieldValue("cron_message_type") === "card";
                          if (!needsCard) return null;
                          return (
                            <>
                              <Form.Item
                                name="card_template_id"
                                label={t("channels.fieldCardTemplateID")}
                                rules={[
                                  {
                                    required: true,
                                    message:
                                      "Please input card template id when message_type=card",
                                  },
                                ]}
                              >
                                <Input placeholder="dt_card_template_xxx" />
                              </Form.Item>
                              <SettingsField
                                name="card_template_key"
                                label={t("channels.fieldCardTemplateKey")}
                                tooltip={t("channels.cardVariableHelp")}
                              >
                                <Input placeholder="content" />
                              </SettingsField>
                              <SettingsField
                                name="card_auto_layout"
                                label={t("channels.cardAutoLayout")}
                                tooltip={t("channels.cardAutoLayoutTooltip")}
                                valuePropName="checked"
                              >
                                <Switch />
                              </SettingsField>
                            </>
                          );
                        }}
                      </Form.Item>
                      <SettingsField
                        name="robot_code"
                        label={t("channels.fieldRobotCode")}
                        tooltip={t("channels.robotCodeHelp")}
                      >
                        <Input placeholder="robot code (default client_id)" />
                      </SettingsField>
                      <SettingsField
                        name="endpoint"
                        label={t("channels.dingtalkEndpoint")}
                        tooltip={t("channels.dingtalkEndpointTooltip")}
                      >
                        <Input placeholder="https://api.dingtalk.com" />
                      </SettingsField>
                      <SettingsField
                        name="at_sender_on_reply"
                        label={t("channels.atSenderOnReply")}
                        tooltip={t("channels.atSenderOnReplyTooltip")}
                        valuePropName="checked"
                      >
                        <Switch />
                      </SettingsField>
                      <SettingsField
                        name="share_session_in_group"
                        label={t("channels.shareSessionInGroup")}
                        valuePropName="checked"
                        tooltip={t("channels.shareSessionInGroupTooltip")}
                      >
                        <Switch />
                      </SettingsField>
                    </div>
                  ),
                },
              ]}
            />
          </>
        );

      case "feishu":
        return (
          <>
            <SettingsField
              name="domain"
              label={t("channels.feishuRegion")}
              initialValue="feishu"
              tooltip={t("channels.feishuRegionTooltip")}
            >
              <Select>
                <Select.Option value="feishu">
                  {t("channels.feishuChina")}
                </Select.Option>
                <Select.Option value="lark">
                  {t("channels.feishuInternational")}
                </Select.Option>
              </Select>
            </SettingsField>
            {(qrcodeAuthProps.available || qrcodeAuthProps.unavailableText) && (
              <QrcodeAuthBlock
                {...qrcodeAuthProps}
                agentId={agentId}
                label={t("channels.feishuScanLogin")}
                buttonText={t("channels.feishuGetQrcode")}
                imageAlt="Feishu QR Code"
                hintText={t("channels.feishuScanHint")}
                channel="feishu"
                successStatus="success"
                successCredentialKey="app_id"
                pollInterval={2000}
                params={{ domain: feishuDomain }}
                onSuccess={(credentials, provenance, custody) => {
                  acceptCredentials(
                    {
                      app_id: credentials.app_id,
                      app_secret: credentials.app_secret,
                    },
                    provenance,
                    custody,
                  );
                  message.success(t("channels.feishuAuthSuccess"));
                }}
                onError={(type) => {
                  if (type === "expired") {
                    message.warning(t("channels.feishuQrcodeExpired"));
                  } else {
                    message.error(t("channels.feishuQrcodeFailed"));
                  }
                }}
              />
            )}
            {qrcodeAuthProps.available && (
              <h3 className={styles.manualTitle}>
                {t("channels.manualCredentials")}
              </h3>
            )}
            <Form.Item
              name="app_id"
              label={t("channels.fieldAppID")}
              rules={[{ required: true }]}
            >
              <Input placeholder="cli_xxx" />
            </Form.Item>
            <Form.Item
              name="app_secret"
              label={t("channels.fieldAppSecret")}
              rules={[{ required: true }]}
            >
              <Input.Password placeholder="App Secret" />
            </Form.Item>
            <Collapse
              {...disclosureProps}
              className={styles.channelDisclosure}
              ghost
              items={[
                {
                  key: "connection",
                  forceRender: true,
                  label: t("channels.optionalConnection"),
                  extra: optionalConfigured ? (
                    <span className={styles.configured}>
                      {t("channels.valuesPresent")}
                    </span>
                  ) : undefined,
                  children: (
                    <>
                      {" "}
                      <Form.Item
                        name="encrypt_key"
                        label={t("channels.fieldEncryptKey")}
                      >
                        <Input placeholder={t("channels.eventEncryption")} />
                      </Form.Item>
                      <Form.Item
                        name="verification_token"
                        label={t("channels.fieldVerificationToken")}
                      >
                        <Input />
                      </Form.Item>
                      <Form.Item
                        name="media_dir"
                        label={t("channels.wechatMediaDir")}
                      >
                        <Input placeholder={defaultMediaDir} />
                      </Form.Item>
                    </>
                  ),
                },
              ]}
            />
            <SettingsField
              name="share_session_in_group"
              label={t("channels.shareSessionInGroup")}
              valuePropName="checked"
              tooltip={t("channels.shareSessionInGroupTooltip")}
            >
              <Switch />
            </SettingsField>
          </>
        );

      case "qq":
        return (
          <>
            <p className={styles.setupNote}>{t("channels.qqSetupGuide")}</p>
            <QrcodeAuthBlock
              {...qrcodeAuthProps}
              agentId={agentId}
              label={t("channels.qqScanAuth")}
              buttonText={t("channels.qqGetQrcode")}
              imageAlt="QQ QR Code"
              hintText={t("channels.qqScanHint")}
              channel="qq"
              successStatus="success"
              successCredentialKey="app_id"
              pollInterval={2000}
              pollTimeout={300000}
              maxPollCount={180}
              onSuccess={(credentials, provenance, custody) => {
                acceptCredentials(
                  {
                    app_id: credentials.app_id,
                    client_secret: credentials.client_secret,
                    user_openid: credentials.user_openid,
                  },
                  provenance,
                  custody,
                );
                message.success(t("channels.qqAuthSuccess"));
              }}
              onError={(type) => {
                if (type === "expired") {
                  message.warning(t("channels.qqQrcodeExpired"));
                } else {
                  message.error(t("channels.qqQrcodeFailed"));
                }
              }}
            />
            <Form.Item
              name="app_id"
              label={t("channels.fieldAppID")}
              rules={[{ required: true }]}
            >
              <Input />
            </Form.Item>
            <Form.Item
              name="client_secret"
              label={t("channels.fieldClientSecret")}
              rules={[{ required: true }]}
            >
              <Input.Password />
            </Form.Item>
            <Form.Item name="user_openid" hidden>
              <Input />
            </Form.Item>
            <SettingsField
              name="ack_message"
              label={t("channels.ackMessage")}
              tooltip={t("channels.ackMessageTooltip")}
            >
              <Input placeholder={t("channels.ackMessagePlaceholder")} />
            </SettingsField>
          </>
        );

      case "telegram":
        return (
          <>
            <Form.Item
              name="bot_token"
              label={t("channels.wechatBotToken")}
              rules={[{ required: true }]}
            >
              <Input.Password placeholder="Telegram bot token from BotFather" />
            </Form.Item>
            <Form.Item name="base_url" label={t("channels.fieldAPIBaseURL")}>
              <Input placeholder="https://tg-api.yourdomain.com" />
            </Form.Item>
            <Form.Item name="http_proxy" label={t("channels.fieldHTTPProxy")}>
              <Input placeholder="http://127.0.0.1:18118" />
            </Form.Item>
            <Form.Item
              name="http_proxy_auth"
              label={t("channels.fieldHTTPProxyAuth")}
            >
              <Input placeholder="user:password" />
            </Form.Item>
            <SettingsField
              name="show_typing"
              label={t("channels.fieldShowTyping")}
              valuePropName="checked"
            >
              <Switch />
            </SettingsField>
          </>
        );

      case "slack":
        return (
          <>
            <SettingsField
              name="bot_token"
              label={t("channels.wechatBotToken")}
              rules={[{ required: true }]}
              tooltip={t("channels.slackBotTokenTooltip")}
            >
              <Input.Password placeholder="xoxb-..." />
            </SettingsField>
            <SettingsField
              name="app_token"
              label={t("channels.slackAppToken")}
              rules={[{ required: true }]}
              tooltip={t("channels.slackAppTokenTooltip")}
            >
              <Input.Password placeholder="xapp-..." />
            </SettingsField>
            <SettingsField
              name="proxy"
              label={t("channels.fieldHTTPProxy")}
              tooltip={t("channels.slackProxyTooltip")}
            >
              <Input placeholder="http://127.0.0.1:18118" />
            </SettingsField>
          </>
        );

      case "mqtt":
        return (
          <>
            <Form.Item
              name="host"
              label={t("channels.fieldMQTTHost")}
              rules={[{ required: true }]}
            >
              <Input placeholder="127.0.0.1" />
            </Form.Item>
            <Form.Item
              name="port"
              label={t("channels.fieldMQTTPort")}
              rules={[
                { required: true },
                {
                  type: "number",
                  min: 1,
                  max: 65535,
                  message: t("channels.portRange"),
                },
              ]}
            >
              <InputNumber
                min={1}
                max={65535}
                style={{ width: "100%" }}
                placeholder="1883"
              />
            </Form.Item>
            <Form.Item
              name="transport"
              label={t("channels.sipTransport")}
              rules={[{ required: true }]}
            >
              <Select>
                <Select.Option value="tcp">MQTT (tcp)</Select.Option>
                <Select.Option value="websockets">
                  WS (websockets)
                </Select.Option>
              </Select>
            </Form.Item>
            <SettingsField
              name="clean_session"
              label={t("channels.fieldCleanSession")}
              valuePropName="checked"
            >
              <Switch defaultChecked />
            </SettingsField>
            <Form.Item
              name="qos"
              label={t("channels.fieldQoS")}
              rules={[{ required: true }]}
            >
              <Select>
                <Select.Option value="0">At Most Once (0)</Select.Option>
                <Select.Option value="1">At Least Once (1)</Select.Option>
                <Select.Option value="2">Exactly Once (2)</Select.Option>
              </Select>
            </Form.Item>
            <Form.Item name="username" label={t("channels.fieldMQTTUsername")}>
              <Input placeholder="Leave blank to disable / not use" />
            </Form.Item>
            <Form.Item name="password" label={t("channels.fieldMQTTPassword")}>
              <Input.Password placeholder="Leave blank to disable / not use" />
            </Form.Item>
            <Form.Item
              name="subscribe_topic"
              label={t("channels.fieldSubscribeTopic")}
              rules={[{ required: true }]}
            >
              <Input placeholder="server/+/up" />
            </Form.Item>
            <Form.Item
              name="publish_topic"
              label={t("channels.fieldPublishTopic")}
              rules={[{ required: true }]}
            >
              <Input placeholder="client/{client_id}/down" />
            </Form.Item>
            <SettingsField
              name="tls_enabled"
              label={t("channels.fieldTLSEnabled")}
              valuePropName="checked"
            >
              <Switch />
            </SettingsField>
            <Form.Item
              name="tls_ca_certs"
              label={t("channels.fieldTLSCACerts")}
            >
              <Input placeholder="Path to CA certificates file" />
            </Form.Item>
            <Form.Item
              name="tls_certfile"
              label={t("channels.fieldTLSCertfile")}
            >
              <Input placeholder="Path to client certificate file" />
            </Form.Item>
            <Form.Item name="tls_keyfile" label={t("channels.fieldTLSKeyfile")}>
              <Input placeholder="Path to client private key file" />
            </Form.Item>
          </>
        );

      case "mattermost":
        return (
          <>
            <Form.Item
              name="url"
              label={t("channels.fieldMattermostURL")}
              rules={[{ required: true }]}
            >
              <Input placeholder="https://mattermost.example.com" />
            </Form.Item>
            <Form.Item
              name="bot_token"
              label={t("channels.wechatBotToken")}
              rules={[{ required: true }]}
            >
              <Input.Password placeholder="Mattermost bot token" />
            </Form.Item>
            <Form.Item name="media_dir" label={t("channels.wechatMediaDir")}>
              <Input placeholder={defaultMediaDir} />
            </Form.Item>
            <SettingsField
              name="show_typing"
              label={t("channels.fieldShowTyping")}
              valuePropName="checked"
            >
              <Switch />
            </SettingsField>
            <SettingsField
              name="thread_follow_without_mention"
              label={t("channels.fieldThreadFollowWithoutMention")}
              valuePropName="checked"
            >
              <Switch />
            </SettingsField>
          </>
        );

      case "voice":
        return (
          <>
            <p className={styles.setupNote}>{t("channels.voiceSetupGuide")}</p>
            <Form.Item
              name="twilio_account_sid"
              label={t("channels.twilioAccountSid")}
              rules={[{ required: true }]}
            >
              <Input placeholder="ACxxxxxxxx" />
            </Form.Item>
            <Form.Item
              name="twilio_auth_token"
              label={t("channels.twilioAuthToken")}
              rules={[{ required: true }]}
            >
              <Input.Password />
            </Form.Item>
            <Form.Item name="phone_number" label={t("channels.phoneNumber")}>
              <Input placeholder="+15551234567" />
            </Form.Item>
            <SettingsField
              name="phone_number_sid"
              label={t("channels.phoneNumberSid")}
              tooltip={t("channels.phoneNumberSidHelp")}
            >
              <Input placeholder="PNxxxxxxxx" />
            </SettingsField>
            <Form.Item name="tts_provider" label={t("channels.ttsProvider")}>
              <Input placeholder="google" />
            </Form.Item>
            <Form.Item name="tts_voice" label={t("channels.ttsVoice")}>
              <Input placeholder="en-US-Journey-D" />
            </Form.Item>
            <Form.Item name="stt_provider" label={t("channels.sttProvider")}>
              <Input placeholder="deepgram" />
            </Form.Item>
            <Form.Item name="language" label={t("channels.language")}>
              <Input placeholder="en-US" />
            </Form.Item>
            <Form.Item
              name="welcome_greeting"
              label={t("channels.welcomeGreeting")}
            >
              <Input.TextArea rows={2} />
            </Form.Item>
          </>
        );

      case "sip":
        return (
          <>
            <p className={styles.setupNote}>{t("channels.sipSetupGuide")}</p>
            <SettingsField
              name="sip_mode"
              label={t("channels.sipMode")}
              tooltip={t("channels.sipModeTooltip")}
            >
              <Select
                options={[
                  { value: "dev", label: t("channels.developmentMode") },
                  { value: "livekit", label: t("channels.productionMode") },
                ]}
              />
            </SettingsField>
            <Form.Item
              shouldUpdate={(
                prev: Record<string, unknown>,
                cur: Record<string, unknown>,
              ) => prev.sip_mode !== cur.sip_mode}
              noStyle
            >
              {({
                getFieldValue,
              }: {
                getFieldValue: (name: string) => unknown;
              }) => (
                <Form.Item name="sip_server" label={t("channels.sipServer")}>
                  <Input
                    placeholder={
                      getFieldValue("sip_mode") === "livekit"
                        ? t("channels.sipServerPlaceholderLivekit")
                        : t("channels.sipServerPlaceholder")
                    }
                  />
                </Form.Item>
              )}
            </Form.Item>
            <Form.Item name="sip_username" label={t("channels.sipUsername")}>
              <Input placeholder="1001" />
            </Form.Item>
            <Form.Item name="sip_password" label={t("channels.sipPassword")}>
              <Input.Password />
            </Form.Item>
            <Form.Item
              name="sip_port"
              label={t("channels.sipPort")}
              rules={[
                {
                  type: "number",
                  min: 1,
                  max: 65535,
                },
              ]}
            >
              <InputNumber
                min={1}
                max={65535}
                style={{ width: "100%" }}
                placeholder="5061"
              />
            </Form.Item>
            <Form.Item name="sip_transport" label={t("channels.sipTransport")}>
              <Select
                options={[
                  { value: "UDP", label: "UDP" },
                  { value: "TCP", label: "TCP" },
                  { value: "TLS", label: "TLS" },
                ]}
              />
            </Form.Item>
            <SettingsField
              name="dashscope_api_key"
              label={t("channels.sipDashscopeApiKey")}
              tooltip={t("channels.sipDashscopeApiKeyTooltip")}
            >
              <Input.Password placeholder="sk-..." />
            </SettingsField>
            <Form.Item name="tts_provider" label={t("channels.ttsProvider")}>
              <Input placeholder="aliyun" />
            </Form.Item>
            <Form.Item name="tts_voice" label={t("channels.ttsVoice")}>
              <Input placeholder="longxiaochun" />
            </Form.Item>
            <Form.Item name="stt_provider" label={t("channels.sttProvider")}>
              <Input placeholder="aliyun" />
            </Form.Item>
            <Form.Item name="language" label={t("channels.language")}>
              <Input placeholder="zh-CN" />
            </Form.Item>
            <Form.Item
              name="welcome_greeting"
              label={t("channels.welcomeGreeting")}
            >
              <Input.TextArea rows={2} />
            </Form.Item>
            <Form.Item
              noStyle
              shouldUpdate={(prev, cur) => prev.sip_mode !== cur.sip_mode}
            >
              {({ getFieldValue }) => {
                if (getFieldValue("sip_mode") !== "livekit") return null;
                return (
                  <>
                    <Form.Item
                      name="livekit_url"
                      label={t("channels.livekitUrl")}
                      rules={[{ required: true }]}
                    >
                      <Input placeholder="ws://localhost:7880" />
                    </Form.Item>
                    <Form.Item
                      name="livekit_api_key"
                      label={t("channels.livekitApiKey")}
                      rules={[{ required: true }]}
                    >
                      <Input />
                    </Form.Item>
                    <Form.Item
                      name="livekit_api_secret"
                      label={t("channels.livekitApiSecret")}
                      rules={[{ required: true }]}
                    >
                      <Input.Password />
                    </Form.Item>
                    <Form.Item
                      name="livekit_sip_trunk_id"
                      label={t("channels.livekitSipTrunkId")}
                    >
                      <Input placeholder="ST_xxxx" />
                    </Form.Item>
                    <SettingsField
                      name="livekit_room_name"
                      label={t("channels.livekitRoomName")}
                      tooltip={t("channels.livekitRoomNameTooltip")}
                    >
                      <Input placeholder="sip-inbound" />
                    </SettingsField>
                  </>
                );
              }}
            </Form.Item>
          </>
        );

      case "wecom":
        return (
          <>
            <ConfigProvider prefixCls="ant">
              <Alert
                type="warning"
                showIcon
                message={t("channels.wecomSetupGuide")}
                style={{ marginBottom: 16 }}
              />
            </ConfigProvider>
            <QrcodeAuthBlock
              {...qrcodeAuthProps}
              agentId={agentId}
              label={t("channels.wecomScanAuth")}
              buttonText={t("channels.loginWeCom")}
              imageAlt="WeCom QR Code"
              hintText={t("channels.wecomAuthHint")}
              channel="wecom"
              successStatus="success"
              successCredentialKey="bot_id"
              pollInterval={3000}
              onSuccess={(credentials, provenance, custody) => {
                acceptCredentials(
                  {
                    bot_id: credentials.bot_id,
                    secret: credentials.secret,
                  },
                  provenance,
                  custody,
                );
                message.success(t("channels.wecomAuthSuccess"));
              }}
              onError={() => {
                message.error(t("channels.wecomQrcodeFailed"));
              }}
            />
            <Form.Item
              name="bot_id"
              label={t("channels.fieldBotID")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldBotID"),
                  }),
                },
              ]}
            >
              <Input placeholder="Bot ID from WeCom backend" />
            </Form.Item>
            <Form.Item
              name="secret"
              label={t("channels.fieldSecret")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldSecret"),
                  }),
                },
              ]}
            >
              <Input.Password placeholder="Secret from WeCom backend" />
            </Form.Item>
            <Form.Item name="media_dir" label={t("channels.wechatMediaDir")}>
              <Input placeholder={defaultMediaDir} />
            </Form.Item>
            <SettingsField
              name="welcome_text"
              label={t("channels.welcomeText")}
              tooltip={t("channels.welcomeTextTooltip")}
            >
              <Input placeholder={t("channels.welcomeTextPlaceholder")} />
            </SettingsField>
            <SettingsField
              name="share_session_in_group"
              label={t("channels.shareSessionInGroup")}
              valuePropName="checked"
              tooltip={t("channels.shareSessionInGroupTooltip")}
            >
              <Switch />
            </SettingsField>
          </>
        );

      case "xiaoyi":
        return (
          <>
            <p className={styles.setupNote}>{t("channels.xiaoyiSetupGuide")}</p>
            <Form.Item
              name="ak"
              label={t("channels.fieldAccessKeyAK")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldAccessKeyAK"),
                  }),
                },
              ]}
            >
              <Input placeholder="Access Key from Huawei Developer Platform" />
            </Form.Item>
            <Form.Item
              name="sk"
              label={t("channels.fieldSecretKeySK")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldSecretKeySK"),
                  }),
                },
              ]}
            >
              <Input.Password placeholder="Secret Key from Huawei Developer Platform" />
            </Form.Item>
            <Form.Item
              name="agent_id"
              label={t("channels.fieldAgentID")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldAgentID"),
                  }),
                },
              ]}
            >
              <Input placeholder="Agent ID from XiaoYi platform" />
            </Form.Item>
          </>
        );

      case "wechat":
        return (
          <>
            <QrcodeAuthBlock
              {...qrcodeAuthProps}
              agentId={agentId}
              label={t("channels.wechatScanLogin")}
              buttonText={t("channels.wechatGetQrcode")}
              imageAlt="WeChat QR Code"
              hintText={t("channels.wechatScanHint")}
              channel="wechat"
              successStatus="confirmed"
              successCredentialKey="bot_token"
              pollInterval={2000}
              onSuccess={(credentials, provenance, custody) => {
                acceptCredentials(
                  {
                    bot_token: credentials.bot_token,
                    ...(credentials.base_url
                      ? { base_url: credentials.base_url }
                      : {}),
                  },
                  provenance,
                  custody,
                );
                message.success(t("channels.wechatLoginSuccess"));
              }}
              onError={(type) => {
                if (type === "expired") {
                  message.warning(t("channels.wechatQrcodeExpired"));
                } else if (type === "account-in-use") {
                  message.error(t("channels.botConflictTitle"));
                } else {
                  message.error(t("channels.wechatQrcodeFailed"));
                }
              }}
            />
            <SettingsField
              name="bot_token"
              label={t("channels.wechatBotToken")}
              tooltip={t("channels.wechatBotTokenTooltip")}
              extra={t("channels.wechatSetupGuide")}
            >
              <Input.Password
                placeholder={t("channels.wechatBotTokenPlaceholder")}
              />
            </SettingsField>
            <SettingsField
              name="bot_token_file"
              label={t("channels.wechatBotTokenFile")}
              tooltip={t("channels.wechatBotTokenFileTooltip")}
            >
              <Input placeholder="<workspace>/wechat/wechat_bot_token" />
            </SettingsField>
            <Form.Item name="media_dir" label={t("channels.wechatMediaDir")}>
              <Input placeholder={defaultMediaDir} />
            </Form.Item>
            <div className={styles.mergeGroup}>
              <SettingsField
                name="message_merge_enabled"
                label={t("channels.wechatMessageMerge")}
                valuePropName="checked"
              >
                <Switch
                  aria-label={t("channels.wechatMessageMerge")}
                  aria-describedby="wechat-merge-limit"
                />
              </SettingsField>
              <p className={styles.setupNote} id="wechat-merge-limit">
                {t("channels.wechatContextTokenLimit")}
              </p>
              <Form.Item
                noStyle
                shouldUpdate={(prev, cur) =>
                  prev.message_merge_enabled !== cur.message_merge_enabled
                }
              >
                {({ getFieldValue }) =>
                  getFieldValue("message_merge_enabled") ? (
                    <SettingsField
                      name="message_merge_delay_ms"
                      label={t("channels.wechatMessageMergeDelayMs")}
                      extra={t("channels.wechatMessageMergeDelayMsTooltip")}
                      className={styles.mergeDelay}
                      initialValue={0}
                      rules={[
                        {
                          validator: (_: unknown, value: unknown) => {
                            if (
                              value === null ||
                              value === undefined ||
                              value === ""
                            ) {
                              return Promise.resolve();
                            }
                            const num = Number(value);
                            if (!Number.isInteger(num) || num < 0) {
                              return Promise.reject(
                                new Error(
                                  t(
                                    "channels.wechatMessageMergeDelayMsValidation",
                                  ),
                                ),
                              );
                            }
                            return Promise.resolve();
                          },
                        },
                      ]}
                    >
                      <NumberStepper
                        min={0}
                        step={100}
                        style={{ width: "100%" }}
                        placeholder="0"
                      />
                    </SettingsField>
                  ) : null
                }
              </Form.Item>
            </div>
          </>
        );

      case "yuanbao":
        return (
          <>
            <Form.Item
              name="app_id"
              label={t("channels.fieldAppID")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldAppID"),
                  }),
                },
              ]}
            >
              <Input placeholder="App ID from Yuanbao platform" />
            </Form.Item>
            <Form.Item
              name="app_secret"
              label={t("channels.fieldAppSecret")}
              rules={[
                {
                  required: true,
                  message: t("channels.requiredField", {
                    field: t("channels.fieldAppSecret"),
                  }),
                },
              ]}
            >
              <Input.Password placeholder="App Secret from Yuanbao platform" />
            </Form.Item>
            <SettingsField
              name="api_domain"
              label={t("channels.fieldAPIDomain")}
              tooltip={t("channels.apiDomainHelp")}
            >
              <Input placeholder="bot.yuanbao.tencent.com" />
            </SettingsField>
            <Form.Item name="media_dir" label={t("channels.wechatMediaDir")}>
              <Input placeholder={defaultMediaDir} />
            </Form.Item>
            <SettingsField
              name="accept_bot_messages"
              label={t("channels.acceptBotMessages")}
              valuePropName="checked"
              tooltip={t("channels.acceptBotMessagesTooltip")}
            >
              <Switch />
            </SettingsField>
          </>
        );

      case "onebot":
        return (
          <>
            <SettingsField
              name="ws_host"
              label={t("channels.fieldWebSocketHost")}
              tooltip={t("channels.onebotWsHostTooltip")}
            >
              <Input placeholder="127.0.0.1" />
            </SettingsField>
            <Form.Item
              name="ws_port"
              label={t("channels.fieldWebSocketPort")}
              rules={[
                { required: true },
                {
                  type: "number",
                  min: 1,
                  max: 65535,
                  message: t("channels.portRange"),
                },
              ]}
            >
              <InputNumber
                min={1}
                max={65535}
                style={{ width: "100%" }}
                placeholder="6199"
              />
            </Form.Item>
            <SettingsField
              name="access_token"
              label={t("channels.fieldAccessToken")}
              tooltip={t("channels.onebotAccessTokenTooltip")}
              rules={
                onebotTokenRequired
                  ? [
                      {
                        required: true,
                        whitespace: true,
                        message: t("channels.onebotAccessTokenRequired"),
                      },
                    ]
                  : []
              }
            >
              <Input.Password placeholder="Access token for authentication" />
            </SettingsField>
            <SettingsField
              name="media_dir"
              label={t("channels.onebotMediaDir")}
              tooltip={t("channels.onebotMediaDirTooltip")}
            >
              <Input placeholder={defaultMediaDir} />
            </SettingsField>
            <SettingsField
              name="media_download_max_mb"
              label={t("channels.onebotMediaDownloadMaxMb")}
              tooltip={t("channels.onebotMediaDownloadMaxMbTooltip")}
              rules={[
                {
                  required: true,
                  message: t("channels.onebotMediaDownloadMaxMbRequired"),
                },
                {
                  type: "number",
                  min: 1,
                  message: t("channels.onebotMediaDownloadMaxMbMin"),
                },
              ]}
            >
              <NumberStepper
                min={1}
                precision={0}
                style={{ width: "100%" }}
                suffix="MB"
              />
            </SettingsField>
            <SettingsField
              name="media_base64"
              label={t("channels.onebotMediaBase64")}
              valuePropName="checked"
              tooltip={t("channels.onebotMediaBase64Tooltip")}
            >
              <Switch />
            </SettingsField>
            {onebotMediaBase64 && (
              <SettingsField
                name="media_base64_max_mb"
                label={t("channels.onebotMediaBase64MaxMb")}
                tooltip={t("channels.onebotMediaBase64MaxMbTooltip")}
                rules={[
                  {
                    required: true,
                    message: t("channels.onebotMediaBase64MaxMbRequired"),
                  },
                  {
                    type: "number",
                    min: 1,
                    message: t("channels.onebotMediaBase64MaxMbMin"),
                  },
                ]}
              >
                <NumberStepper
                  min={1}
                  precision={0}
                  style={{ width: "100%" }}
                  suffix="MB"
                />
              </SettingsField>
            )}
            <SettingsField
              name="share_session_in_group"
              label={t("channels.shareSessionInGroup")}
              valuePropName="checked"
              tooltip={t("channels.shareSessionInGroupTooltip")}
            >
              <Switch />
            </SettingsField>
          </>
        );

      default:
        return null;
    }
  };

  // ── Custom channel fields (key-value editor) ─────────────────────────────

  const renderStructuredField = (
    name: string,
    label: string,
    kind?: "array" | "object",
    required = false,
    defaultValue?: unknown,
  ) => (
    <Form.Item
      key={name}
      name={name}
      label={label}
      required={required}
      initialValue={defaultValue}
      getValueProps={(value) => ({
        value:
          typeof value === "string" ? value : JSON.stringify(value, null, 2),
      })}
      normalize={(value: string) => {
        if (!value.trim()) return undefined;
        try {
          return JSON.parse(value);
        } catch {
          return value;
        }
      }}
      rules={[
        {
          validator: (_, value) => {
            if (value === undefined || value === null) {
              return required
                ? Promise.reject(new Error(`Please enter ${label}`))
                : Promise.resolve();
            }
            return typeof value === "object" &&
              (kind === undefined ||
                (kind === "array"
                  ? Array.isArray(value)
                  : !Array.isArray(value)))
              ? Promise.resolve()
              : Promise.reject(new Error("Enter a valid JSON object or array"));
          },
        },
      ]}
    >
      <Input.TextArea autoSize={{ minRows: 2, maxRows: 10 }} />
    </Form.Item>
  );

  const renderCustomExtraFields = (
    values: Record<string, unknown> | undefined,
  ) => {
    // If we have a schema from the plugin system, render based on it
    if (channelSchema && channelSchema.config_fields.length > 0) {
      return (
        <>
          {channelSchema.description && (
            <div className={styles.schemaDescription}>
              {channelSchema.description}
            </div>
          )}
          {channelSchema.config_fields
            .filter((field) => !BASE_FIELDS.includes(field.name))
            .map((field) => {
              const fieldLabel = resolveLocalized(field.label, i18n.language);
              const fieldHelp =
                resolveLocalized(field.help, i18n.language) || undefined;
              const fieldPlaceholder = resolveLocalized(
                field.placeholder,
                i18n.language,
              );
              const rules = field.required
                ? [{ required: true, message: `Please enter ${fieldLabel}` }]
                : undefined;

              switch (field.type) {
                case "json":
                  return renderStructuredField(
                    field.name,
                    fieldLabel,
                    field.json_type,
                    field.required,
                    field.default,
                  );
                case "password":
                  return (
                    <SettingsField
                      key={field.name}
                      name={field.name}
                      label={fieldLabel}
                      rules={rules}
                      tooltip={fieldHelp}
                      initialValue={field.default}
                    >
                      <Input.Password placeholder={fieldPlaceholder} />
                    </SettingsField>
                  );
                case "number":
                  return (
                    <SettingsField
                      key={field.name}
                      name={field.name}
                      label={fieldLabel}
                      rules={rules}
                      tooltip={fieldHelp}
                      initialValue={field.default}
                    >
                      <InputNumber
                        style={{ width: "100%" }}
                        placeholder={fieldPlaceholder}
                      />
                    </SettingsField>
                  );
                case "switch":
                  return (
                    <SettingsField
                      key={field.name}
                      name={field.name}
                      label={fieldLabel}
                      valuePropName="checked"
                      tooltip={fieldHelp}
                      initialValue={field.default}
                    >
                      <Switch />
                    </SettingsField>
                  );
                case "select":
                  return (
                    <SettingsField
                      key={field.name}
                      name={field.name}
                      label={fieldLabel}
                      rules={rules}
                      tooltip={fieldHelp}
                      initialValue={field.default}
                    >
                      <Select
                        placeholder={fieldPlaceholder}
                        options={(field.options || []).map((opt) => ({
                          label: opt,
                          value: opt,
                        }))}
                      />
                    </SettingsField>
                  );
                default:
                  return (
                    <SettingsField
                      key={field.name}
                      name={field.name}
                      label={fieldLabel}
                      rules={rules}
                      tooltip={fieldHelp}
                      initialValue={field.default}
                    >
                      <Input placeholder={fieldPlaceholder} />
                    </SettingsField>
                  );
              }
            })}
        </>
      );
    }

    // Fallback: infer field types from existing values (legacy behavior)
    if (!values) return null;
    const extraKeys = Object.keys(values).filter(
      (k) => !BASE_FIELDS.includes(k),
    );
    if (extraKeys.length === 0) return null;

    return (
      <>
        <div style={{ marginBottom: 8, fontWeight: 500 }}>Custom Fields</div>
        {extraKeys.map((fieldKey) => {
          const value = values[fieldKey];
          if (value === null || typeof value === "object")
            return renderStructuredField(fieldKey, fieldKey);
          return (
            <Form.Item
              key={fieldKey}
              name={fieldKey}
              label={fieldKey}
              valuePropName={typeof value === "boolean" ? "checked" : "value"}
            >
              {typeof value === "boolean" ? (
                <Switch />
              ) : typeof value === "number" ? (
                <InputNumber style={{ width: "100%" }} />
              ) : (
                <Input />
              )}
            </Form.Item>
          );
        })}
      </>
    );
  };

  // ── Drawer title ─────────────────────────────────────────────────────────

  const availability = channelSchema?.availability;
  const runtimeLabel =
    availability &&
    t("channels.runtime." + availability, availability.replace(/_/g, " "));
  const quietStatus =
    (availability === "running" || availability === "validated") &&
    !channelSchema?.repair &&
    !channelSchema?.diagnostic;
  const drawerTitle = (
    <div className={styles.drawerTitle}>
      <span>
        {label
          ? `${label} ${t("channels.settings")}`
          : t("channels.channelSettings")}
      </span>
      {activeKey &&
        CHANNEL_DOC_EN_URLS[activeKey] &&
        CHANNEL_DOC_ZH_URLS[activeKey] && (
          <Button
            type="text"
            size="small"
            icon={<LinkOutlined size="1em" />}
            onClick={() => {
              const url =
                CHANNEL_DOC_EN_URLS[activeKey]! ||
                CHANNEL_DOC_ZH_URLS[activeKey]!;
              const isQwenPawDoc = url.includes(
                "qwenpaw.agentscope.io/docs/channels/",
              );
              const finalUrl =
                isQwenPawDoc && currentLang === "zh"
                  ? CHANNEL_DOC_ZH_URLS[activeKey]!
                  : CHANNEL_DOC_EN_URLS[activeKey]!;
              openExternalLink(finalUrl);
            }}
            className={styles.dingtalkDocBtn}
          >
            {t("header.docs")}
          </Button>
        )}
      {/* Plugin channels: doc button driven by schema.doc_url.
          Guarded so built-in channels (present in the maps above) never
          reach this branch, keeping their behavior byte-for-byte. */}
      {(() => {
        if (!activeKey) return null;
        if (CHANNEL_DOC_EN_URLS[activeKey] || CHANNEL_DOC_ZH_URLS[activeKey])
          return null;
        const url = resolveLocalized(channelSchema?.doc_url, i18n.language);
        if (!/^https?:\/\//i.test(url)) return null;
        return (
          <Button
            type="text"
            size="small"
            icon={<LinkOutlined size="1em" />}
            onClick={() => openExternalLink(url)}
            className={styles.dingtalkDocBtn}
          >
            {t("header.docs")}
          </Button>
        );
      })()}
      {activeKey === "voice" && (
        <Button
          type="text"
          size="small"
          icon={<LinkOutlined size="1em" />}
          onClick={() => openExternalLink(TWILIO_CONSOLE_URL)}
          className={styles.dingtalkDocBtn}
          style={{ color: "var(--app-accent)" }}
        >
          {t("channels.voiceSetupLink")}
        </Button>
      )}
      <div className={styles.saveLine} role="status">
        {quietStatus && <span>{runtimeLabel}</span>}
        {saveFailed ? (
          <span className={styles.failedSave}>
            {label} · {t("common.autoSaveFailed")}
            <Button
              type="link"
              size="small"
              loading={saving}
              onClick={() => void flush()}
            >
              {t("common.retry")}
            </Button>
          </span>
        ) : (
          t("channels.autoSaveRule")
        )}
      </div>
    </div>
  );

  // ── Render ───────────────────────────────────────────────────────────────

  const prepareSave = async (
    enqueue?: (save: () => Promise<boolean>) => void,
  ) => {
    if (!activeKey) return undefined;
    const readValues = () => {
      const values = form.getFieldsValue();
      // QR providers can return credentials without a visible form item.
      for (const field of authorization.current?.fields ?? [])
        values[field] = form.getFieldValue(field);
      return values;
    };
    // Registration changes when conditional controls mount/unmount. Observe
    // the full store for edits, but submit only active fields after validation.
    const validationValues = JSON.stringify(form.getFieldsValue(true));
    const validationFields = JSON.stringify(Object.keys(form.getFieldsValue()));
    const revision = formRevision.current;
    const generation = scopeGeneration.current;
    const capturedAuthorization = authorization.current
      ? {
          provenance: { ...authorization.current.provenance },
          fields: [...authorization.current.fields],
          receipt: authorization.current.receipt,
          custody: authorization.current.custody,
        }
      : undefined;
    const currentScope = () =>
      generation === scopeGeneration.current &&
      (useAgentStore.getState().selectedAgent || "default") === agentId;
    const current = () =>
      currentScope() &&
      revision === formRevision.current &&
      JSON.stringify(form.getFieldsValue(true)) === validationValues;
    try {
      await form.validateFields();
    } catch (error) {
      // A field's own onChange validation can supersede the eager whole-form
      // validation. Revalidate once, only while this exact snapshot is current.
      if (
        !current() ||
        !error ||
        typeof error !== "object" ||
        !("outOfDate" in error) ||
        error.outOfDate !== true ||
        !("errorFields" in error) ||
        !Array.isArray(error.errorFields) ||
        error.errorFields.length !== 0
      )
        return undefined;
      try {
        await form.validateFields();
      } catch {
        return undefined;
      }
    }
    if (!current()) return undefined;
    if (
      JSON.stringify(Object.keys(form.getFieldsValue())) !== validationFields
    ) {
      try {
        await form.validateFields();
      } catch {
        return undefined;
      }
      if (!current()) return undefined;
    }
    const snapshot = { ...initialValues, ...structuredClone(readValues()) };
    const { auth_method, ...rest } = snapshot;
    const body =
      activeKey !== "matrix"
        ? snapshot
        : auth_method === "password"
        ? { ...rest, access_token: "" }
        : auth_method === "token"
        ? { ...rest, password: "", encryption: false }
        : rest;
    const job = captureChannelSaveJob({
      agentId,
      channel: activeKey,
      body: normalizeChannelSubmitValues(activeKey, body),
      authSession: capturedAuthorization?.provenance.token,
      formRevision: revision,
    });
    // Validation transfers custody to this immutable task. Later navigation,
    // unmount or retry must not reread the form or discard the validated write.
    const submit = async () => {
      const committed = capturedAuthorization?.receipt.credentials;
      const alreadyCommitted =
        committed &&
        job.authSession &&
        capturedAuthorization.provenance.agentId === job.agentId &&
        capturedAuthorization.provenance.channel === job.channel &&
        capturedAuthorization.provenance.token === job.authSession &&
        Object.entries(committed).every(
          ([key, value]) => job.body[key] === value,
        );
      const submittedJob = alreadyCommitted
        ? captureChannelSaveJob({ ...job, authSession: undefined })
        : job;
      let saved: void | boolean = undefined;
      if (onSubmitSnapshot) saved = await onSubmitSnapshot(submittedJob);
      else {
        if (job.authSession)
          throw new Error("Authorization save requires its session provenance");
        return (await onSubmit(job.body)) !== false;
      }
      if (saved === false) return true;
      if (saved === true && capturedAuthorization && submittedJob.authSession) {
        // Only this authorization batch shares the receipt. Its queued jobs
        // retain it across navigation; the next scope cannot acquire it.
        capturedAuthorization.receipt.credentials = Object.fromEntries(
          capturedAuthorization.fields.map((key) => [key, job.body[key]]),
        );
      }
      if (
        saved === true &&
        currentScope() &&
        authorization.current?.provenance.token === job.authSession
      ) {
        authorization.current = undefined;
      }
      return true;
    };
    // Claim and enqueue without an intervening await: cleanup must see either
    // an owned QR session or a validated task already in the existing queue.
    if (capturedAuthorization && !capturedAuthorization.custody.take())
      return undefined;
    // Keep failed edits and Retry inside the owning drawer. A detached
    // job still uses the shared hook's captured retry after navigation.
    const save = async () => {
      try {
        const result = await submit();
        if (currentScope() && result) setSaveFailed(false);
        return result;
      } catch (error) {
        if (!currentScope()) throw error;
        if (revision === formRevision.current) setSaveFailed(true);
        return false;
      }
    };
    enqueue?.(save);
    return save;
  };
  const { schedule, flush, requestClose } = useAutoSave(async () => {
    const save = await prepareSave();
    return save ? save() : false;
  });
  const validateAndSchedule = () => {
    setSaveFailed(false);
    pendingValidation.current = prepareSave(schedule)
      .then((save) => !!save)
      .catch(() => {
        message.error(t("common.autoSaveFailed"));
        return false;
      });
  };
  const scheduleSnapshot = (changed: Record<string, unknown>) => {
    formRevision.current += 1;
    if (authorization.current?.fields.some((field) => field in changed)) {
      authorization.current.custody.cancel();
      authorization.current = undefined;
    }
    validateAndSchedule();
  };
  const acceptCredentials = (
    values: Record<string, string>,
    provenance: ChannelAuthProvenance,
    custody: ChannelQrcodeCustody,
  ) => {
    if (provenance.agentId !== agentId || provenance.channel !== activeKey)
      return;
    form.setFieldsValue(values);
    formRevision.current += 1;
    authorization.current = {
      provenance: { ...provenance },
      custody,
      receipt: {},
      fields: [
        ...Object.keys(values),
        "bot_token_file",
        ...(activeKey === "wechat" ? ["base_url"] : []),
      ],
    };
    validateAndSchedule();
  };

  return (
    <Drawer
      width={640}
      placement="right"
      title={drawerTitle}
      open={open}
      onClose={() => {
        const generation = scopeGeneration.current;
        void (async () => {
          const validated = await pendingValidation.current;
          if (generation !== scopeGeneration.current) return;
          if (validated === false) schedule();
          await requestClose(() => {
            if (generation === scopeGeneration.current) onClose();
          });
        })();
      }}
      destroyOnHidden
      footer={null}
      key={activeKey} // Force remount when switching channels
    >
      {channelSchema?.update && (
        <Alert
          type="info"
          showIcon
          message={t("channels.update.available", {
            version: channelSchema.update.version,
          })}
          action={
            <Button
              loading={updating}
              disabled={repairing || !pluginId || pluginBusy(pluginId)}
              onClick={async () => {
                if (!pluginId || !reserveCatalog(pluginId)) return;
                setUpdating(true);
                try {
                  const result = await runPluginInstall(
                    () => channelApi.updateChannelPlugin(channelSchema.update!),
                    t,
                  );
                  if (result === null) return;
                  await onRuntimeChange?.();
                } catch (error) {
                  message.error(
                    error instanceof Error ? error.message : String(error),
                  );
                } finally {
                  releaseCatalog(pluginId);
                  setUpdating(false);
                }
              }}
            >
              {t("channels.update.action")}
            </Button>
          }
        />
      )}
      {channelSchema?.availability && !quietStatus && (
        <Alert
          type="info"
          showIcon
          message={runtimeLabel}
          description={
            channelSchema.diagnostic &&
            pluginErrorMessage(
              channelSchema.diagnostic,
              t("pluginManager.installFailed"),
              t,
            )
          }
          action={
            channelSchema.repair && (
              <Button
                loading={repairing}
                disabled={updating}
                onClick={async () => {
                  setRepairing(true);
                  try {
                    const result = await runPluginInstall(
                      () => channelApi.repairChannel(channelSchema.repair!),
                      t,
                    );
                    if (result === null) return;
                    await onRuntimeChange?.();
                  } catch (error) {
                    message.error(
                      pluginErrorMessage(
                        error,
                        t("pluginManager.installFailed"),
                        t,
                      ),
                    );
                  } finally {
                    setRepairing(false);
                  }
                }}
              >
                {t(
                  `channels.runtime.${channelSchema.repair.action}`,
                  channelSchema.repair.action,
                )}
              </Button>
            )
          }
        />
      )}
      {activeKey && (
        <Form
          form={form}
          data-settings-target={activeKey ? `channel:${activeKey}` : undefined}
          layout="vertical"
          className={styles.channelForm}
          initialValues={formInitialValues}
          onFinishFailed={() =>
            setExpandedSections([
              "credentials",
              "connection",
              "delivery",
              "presentation",
              "advanced",
            ])
          }
          onValuesChange={scheduleSnapshot}
          onFinish={() => void flush()}
        >
          <SettingsField
            hidden={activeKey === "console"}
            name="enabled"
            label={t("channels.enableChannel")}
            className={styles.activation}
            valuePropName="checked"
          >
            <Switch
              aria-label={t("channels.enableChannel")}
              disabled={activeKey === "console"}
            />
          </SettingsField>

          {renderKnownChannelFields(channelSchema?.form_kind ?? activeKey) ??
            (isBuiltin ? null : renderCustomExtraFields(initialValues))}

          <Collapse
            {...disclosureProps}
            className={styles.channelDisclosure}
            ghost
            items={[
              {
                key: "presentation",
                label: t(
                  "channels.presentationSettings",
                  "Message presentation",
                ),
                forceRender: true,
                children: (
                  <div className={styles.presentationGrid}>
                    {activeKey !== "voice" && (
                      <Form.Item
                        name="bot_prefix"
                        label={t("channels.botPrefix")}
                      >
                        <Input placeholder="@bot" />
                      </Form.Item>
                    )}
                    <>
                      <SettingsField
                        name="show_tool_calls"
                        label={t("channels.showToolCalls")}
                        valuePropName="checked"
                        tooltip={t("channels.showToolCallsTooltip")}
                      >
                        <Switch />
                      </SettingsField>
                      {showToolCalls && (
                        <SettingsField
                          name="tool_call_max_length"
                          label={t("channels.toolCallMaxLength")}
                          tooltip={t("channels.toolMaxLengthTooltip")}
                        >
                          <NumberSlider
                            min={0}
                            max={2000}
                            stepper={{
                              id: "tool_call_max_length",
                              sliderOnlyMax: true,
                            }}
                            label={t("channels.toolCallMaxLength")}
                          />
                        </SettingsField>
                      )}
                      <SettingsField
                        name="show_tool_results"
                        label={t("channels.showToolResults")}
                        valuePropName="checked"
                        tooltip={t("channels.showToolResultsTooltip")}
                      >
                        <Switch />
                      </SettingsField>
                      {showToolResults && (
                        <SettingsField
                          name="tool_result_max_length"
                          label={t("channels.toolResultMaxLength")}
                          tooltip={t("channels.toolMaxLengthTooltip")}
                        >
                          <NumberSlider
                            min={0}
                            max={2000}
                            stepper={{
                              id: "tool_result_max_length",
                              sliderOnlyMax: true,
                            }}
                            label={t("channels.toolResultMaxLength")}
                          />
                        </SettingsField>
                      )}
                      {activeKey !== "console" && (
                        <SettingsField
                          name="show_thinking"
                          label={t("channels.showThinking")}
                          valuePropName="checked"
                          tooltip={t("channels.showThinkingTooltip")}
                        >
                          <Switch />
                        </SettingsField>
                      )}
                    </>
                    {(activeKey === "wecom" ||
                      activeKey === "telegram" ||
                      activeKey === "dingtalk" ||
                      activeKey === "feishu" ||
                      activeKey === "qq" ||
                      activeKey === "discord" ||
                      activeKey === "slack" ||
                      activeKey === "matrix" ||
                      activeKey === "xiaoyi") && (
                      <>
                        <SettingsField
                          name="streaming_enabled"
                          label={t("channels.streamingEnabled")}
                          valuePropName="checked"
                          tooltip={
                            activeKey === "dingtalk"
                              ? t("channels.streamingEnabledDingtalkHint")
                              : activeKey === "feishu"
                              ? t("channels.streamingEnabledFeishuHint")
                              : activeKey === "qq"
                              ? t("channels.streamingEnabledQQHint")
                              : undefined
                          }
                        >
                          <Switch />
                        </SettingsField>
                        {activeKey === "feishu" && streamingEnabled && (
                          <SettingsField
                            name="auto_collapse_thinking"
                            label={t("channels.autoCollapseThinking")}
                            valuePropName="checked"
                            tooltip={t("channels.autoCollapseThinkingTooltip")}
                          >
                            <Switch />
                          </SettingsField>
                        )}
                      </>
                    )}
                  </div>
                ),
              },
            ]}
          />

          {searchRequest?.surface === "channel" &&
            !searchRequest.channelKey &&
            activeKey &&
            !CHANNELS_WITH_ACCESS_CONTROL.includes(activeKey) && (
              <Alert
                type="info"
                data-settings-target={searchRequest.targetId}
                message={t(
                  "settingsCenter.searchUnsupportedChannel",
                  "This channel does not support these access control settings.",
                )}
              />
            )}
          {activeKey !== "console" && (
            <Collapse
              {...disclosureProps}
              ghost
              className={styles.channelDisclosure}
              items={[
                {
                  key: "advanced",
                  label: t("channels.advancedSettings", "Advanced settings"),
                  forceRender: true,
                  children: (
                    <>
                      {CHANNELS_WITH_ACCESS_CONTROL.includes(activeKey) &&
                        renderAccessControlFields()}
                      {activeKey === "feishu" && (
                        <SettingsField
                          name="ignore_mention_all"
                          label={t("channels.ignoreMentionAll")}
                          valuePropName="checked"
                          tooltip={t("channels.ignoreMentionAllTooltip")}
                        >
                          <Switch />
                        </SettingsField>
                      )}
                      {activeKey !== "console" && (
                        <SettingsField
                          className={styles.noTextDebounceItem}
                          name="no_text_debounce"
                          label={t("channels.noTextDebounce")}
                          valuePropName="checked"
                          tooltip={t("channels.noTextDebounceTooltip")}
                        >
                          <Switch />
                        </SettingsField>
                      )}
                    </>
                  ),
                },
              ]}
            />
          )}
        </Form>
      )}
    </Drawer>
  );
}
